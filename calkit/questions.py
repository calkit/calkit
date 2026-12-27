"""Checking a project's questions against their evidence.

An answer is a claim about evidence, and the check asks whether that
evidence is there and current. Nothing here judges the prose.

Numbers are templated, not retyped. A ``value`` evidence entry names one
value in a results file, and the question's text can refer to it with
Python format syntax, ``"about {improvement:.1f}x"``; the text is rendered
from the file whenever it is shown, so a number in an answer is always the
pipeline's own. A ``result`` entry with ``values`` names several related
values in one file, e.g., the outputs of one calculation, the same way.

What can go wrong, worst first: the evidence isn't there at all (never run,
never pushed, or pinned to a Git ref that doesn't exist); a reference is
broken (a key that doesn't resolve, a placeholder that names no evidence, a
label missing from the LaTeX, lines a cited file no longer has); the stage
that produces it is out of date, so
what's on disk isn't what the project would produce now; or the stage is
frozen, or downstream of one, and its inputs or outputs have moved from
what dvc.lock records, in which case the pipeline will never rerun it --
and only a ``git_ref`` on the citation says which version is meant. A
frozen stage that still matches dvc.lock is as current as any other.

Evidence pinned with ``git_ref`` is checked at that ref rather than in the
working tree. A pin is a claim about one version, so nothing about the
current pipeline can make it stale; what can go wrong is the ref or the
path not being there.

Git history is read for context, not for a verdict: when a cited value
changed after the commit that last edited the question, the report says so
and what it was, since that is worth a reader's attention. It is not a
failure -- prose can stay true while a number moves, and a templated number
updates itself.

Whether the answer holds is a person's call, recorded as a sign-off of one
of two kinds. A verification says the stages behind the evidence implement
the question's approach, i.e., the answer was worked out right. A
validation says the approach suits the question and the evidence justifies
the answer, i.e., the right thing was worked out. Each applies to the
project as of the commit that added it. A verification goes stale when the
approach or any of those stages changes, and a validation when the
question or its evidence does. A stale sign-off fails the check: someone
signed off on something that is no longer there.
"""

from __future__ import annotations

import datetime
import glob
import io
import json
import os
import posixpath
import re
import string
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, computed_field

import calkit
import calkit.file_parts
from calkit.conditions import (
    evaluate_condition,
    is_conditional,
    parse_conditional,
    select_branch,
)

EvidenceStatus = Literal[
    "ok",
    "changed",
    "missing",
    "stale",
    "frozen",
    "error",
    "skipped",
    "unattributed",
]
QuestionStatus = Literal[
    "ok",
    "stale",
    "frozen",
    "missing",
    "error",
    "unanswered",
    "no-evidence",
]
CALKIT_YAML = "calkit.yaml"


class EvidenceCheck(BaseModel):
    """The result of checking one evidence entry."""

    #: None for a plain file cited by path
    kind: str | None
    path: str
    key: str | None = None
    #: The lines a plain file is cited at, e.g., "8" or "8-12"
    lines: str | None = None
    name: str | None = None
    status: EvidenceStatus
    message: str | None = None
    #: Current value, for value evidence
    current: Any = None
    #: Current values by name, for result evidence with values
    values: dict[str, Any] | None = None
    #: The pipeline stage that produces the path, if any
    stage: str | None = None
    #: The Git ref this citation pins itself to, if any
    git_ref: str | None = None


SignOffStatus = Literal["none", "current", "stale"]


class SignOffCheck(BaseModel):
    """The result of checking one verification or validation."""

    #: The signer's name, or their email if no name is given
    by: str
    date: str | None = None
    notes: str | None = None
    #: Generative AI tools they used
    with_ai: list[str] = Field(default_factory=list)
    status: Literal["current", "stale", "unchecked"]
    #: Commit that added the sign-off, if committed
    commit: str | None = None
    message: str | None = None


class QuestionCheck(BaseModel):
    """The result of checking one question."""

    #: 1-based, matching ``calkit list questions``
    index: int
    #: The subproject it belongs to, relative to the project, if not this one
    project: str | None = None
    question: str
    answered: bool
    status: QuestionStatus
    #: Commit at which the question was last edited, if committed
    commit: str | None = None
    message: str | None = None
    evidence: list[EvidenceCheck] = Field(default_factory=list)
    #: Stages behind the evidence, upstream first
    stages: list[str] = Field(default_factory=list)
    hypothesis: bool = False
    approach: bool = False
    verifications: list[SignOffCheck] = Field(default_factory=list)
    validations: list[SignOffCheck] = Field(default_factory=list)

    # Stale if any one is, since each person vouches for what they checked
    @computed_field  # type: ignore[prop-decorator]
    @property
    def verification_status(self) -> SignOffStatus:
        return _sign_off_status(self.verifications)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def validation_status(self) -> SignOffStatus:
        return _sign_off_status(self.validations)


def _sign_off_status(checks: list[SignOffCheck]) -> SignOffStatus:
    if not checks:
        return "none"
    if any(c.status == "stale" for c in checks):
        return "stale"
    return "current"


class QuestionsStatus(BaseModel):
    """The result of checking every question in a project."""

    questions: list[QuestionCheck] = Field(default_factory=list)

    @property
    def stale(self) -> list[QuestionCheck]:
        """Answers whose evidence the pipeline would rebuild."""
        return [q for q in self.questions if q.status == "stale"]

    @property
    def frozen(self) -> list[QuestionCheck]:
        """Answers resting on a frozen stage, with no ref pinning them."""
        return [q for q in self.questions if q.status == "frozen"]

    @property
    def missing(self) -> list[QuestionCheck]:
        """Answers citing evidence that isn't there."""
        return [q for q in self.questions if q.status == "missing"]

    @property
    def errors(self) -> list[QuestionCheck]:
        return [q for q in self.questions if q.status == "error"]

    @property
    def stale_verifications(self) -> list[QuestionCheck]:
        """Questions verified against an approach or stages that changed."""
        return [q for q in self.questions if q.verification_status == "stale"]

    @property
    def stale_validations(self) -> list[QuestionCheck]:
        """Questions validated against text or evidence that changed."""
        return [q for q in self.questions if q.validation_status == "stale"]

    @property
    def answered(self) -> list[QuestionCheck]:
        return [q for q in self.questions if q.answered]

    @property
    def changed(self) -> list[EvidenceCheck]:
        """Evidence that moved after the question was last edited.

        Context rather than a verdict: a number can change without making
        the sentence around it wrong, and a templated one rewrites itself.
        """
        return [
            ev
            for q in self.questions
            for ev in q.evidence
            if ev.status == "changed"
        ]

    @property
    def ok(self) -> bool:
        """True if no answered question is missing, stale, broken, or signed
        off on something that has since changed.

        Frozen evidence doesn't fail the check: nothing can be re-run to fix
        it, and whether a pin is wanted is the author's call. Nor does a
        question nobody has signed off on, since signing off is opt-in.
        """
        return (
            not self.missing
            and not self.stale
            and not self.errors
            and not self.stale_verifications
            and not self.stale_validations
        )

    @property
    def unattributed(self) -> list[EvidenceCheck]:
        """Evidence entries nothing in the project accounts for."""
        return [
            ev
            for q in self.questions
            for ev in q.evidence
            if ev.status == "unattributed"
        ]

    @property
    def deprecated(self) -> list[EvidenceCheck]:
        """Evidence entries still written as a 'result' with a key."""
        return [
            ev
            for q in self.questions
            for ev in q.evidence
            if ev.kind == "result" and ev.key
        ]


# -- values and templates ---------------------------------------------------


def parse_evidence_text(text: str, path: str) -> Any:
    """Parse the contents of a results file, by the extension of ``path``."""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".yaml", ".yml"):
        return calkit.ryaml.load(text)
    if ext == ".json":
        return json.loads(text)
    if ext == ".toml":
        try:
            import tomllib
        except ImportError:
            # Python 3.10
            import tomlkit

            return tomlkit.parse(text).unwrap()
        return tomllib.loads(text)
    raise ValueError(
        f"Cannot read a value from {path}: only JSON, YAML, and TOML "
        "results files are supported"
    )


def read_evidence_file(path: str) -> Any:
    """Read a results file, by extension."""
    with open(path, encoding="utf-8") as f:
        return parse_evidence_text(f.read(), path)


def resolve_key(
    data: Any, key: str, by_name: Callable[[dict], dict] | None = None
) -> Any:
    """Look up ``key`` in a loaded results file.

    The key is split on dots and walked, with integer parts indexing into
    lists, so ``results.case-a.score`` reaches into nested output. At each
    level the longest run of parts that names a key wins, so keys that
    contain dots work at any depth, e.g., ``sweep.back_off_1.50_k.failed``.
    ``by_name`` gives a mapping by its keys' names, if they aren't its keys.
    """

    def walk(node: Any, parts: list[str]) -> Any:
        if not parts:
            return node
        if isinstance(node, dict):
            if by_name is not None:
                node = by_name(node)
            # Only runs no longer than its longest key, so a key of many
            # parts isn't joined at every length
            longest = max(
                (len(k) for k in node if isinstance(k, str)), default=0
            )
            n_parts = 0
            size = -1
            while (
                n_parts < len(parts)
                and size + 1 + len(parts[n_parts]) <= longest
            ):
                size += 1 + len(parts[n_parts])
                n_parts += 1
            for end in range(n_parts, 0, -1):
                name = ".".join(parts[:end])
                if name in node:
                    try:
                        return walk(node[name], parts[end:])
                    except KeyError:
                        continue
            raise KeyError(key)
        if isinstance(node, list) and re.fullmatch(r"-?\d+", parts[0]):
            try:
                item = node[int(parts[0])]
            except IndexError:
                # An index past the end of a list is a key that isn't
                # there, and callers handle a missing key
                raise KeyError(key)
            return walk(item, parts[1:])
        raise KeyError(key)

    return walk(data, key.split("."))


class _Formatter(string.Formatter):
    """``str.format`` that treats the whole field name as a lookup key.

    The stock formatter reads ``{a.b}`` as attribute access and ``{a[0]}``
    as indexing, which would make a dotted evidence name unusable and would
    let a template reach into objects. Here a field name is only ever a
    name in the values mapping.
    """

    def get_field(self, field_name: str, args: Any, kwargs: Any) -> Any:
        if field_name not in kwargs:
            raise KeyError(field_name)
        return kwargs[field_name], field_name

    def format_field(self, value: Any, format_spec: str) -> Any:
        from calkit.results import format_with_spec

        # A value the spec can't format, e.g., a null under ':.2f', raises
        # TypeError, which callers don't expect; as ValueError it is
        # reported as a template that cannot render rather than a crash
        try:
            return format_with_spec(value, format_spec)
        except TypeError as e:
            raise ValueError(
                f"{value!r} cannot be formatted as {format_spec!r}"
            ) from e


_FORMATTER = _Formatter()
_PLACEHOLDER = re.compile(r"(?<!\{)\{([^{}:!]+)(?:[:!][^{}]*)?\}(?!\})")


def placeholders(text: str) -> list[str]:
    """Names referenced by ``{name...}`` placeholders in ``text``."""
    return [m.group(1) for m in _PLACEHOLDER.finditer(text or "")]


def _placeholder_problems(text: str, values: dict[str, Any]) -> list[str]:
    if "{" not in text:
        return []
    try:
        _FORMATTER.vformat(text, (), values)
    except KeyError as e:
        return [
            f"placeholder {{{e.args[0]}}} names no evidence; write "
            "'{{' and '}}' for braces meant to stay in the text"
        ]
    except (ValueError, IndexError) as e:
        return [f"cannot render {text[:40]!r}...: {e}"]
    return []


def check_conditional(clauses: dict, values: dict[str, Any]) -> list[str]:
    """Problems with every clause of a conditional, not just the one chosen.

    The clauses the current values don't select are the ones a rerun will
    reach, so a typo in them is an error now rather than after the rerun.
    """
    try:
        parsed = parse_conditional(clauses)
    except ValueError as e:
        return [f"conditional answer: {e}"]
    messages: list[str] = []
    held = False
    for condition, wording in parsed:
        if condition is None:
            held = True
        else:
            try:
                held = evaluate_condition(condition, values) or held
            except KeyError as e:
                messages.append(
                    f"condition {condition!r} names no evidence {e.args[0]!r}"
                )
            except ValueError as e:
                messages.append(str(e))
        messages += _placeholder_problems(wording, values)
    if not messages and not held:
        messages.append(
            "no condition of the conditional answer holds and there is no "
            "'else' clause"
        )
    return messages


def render(text: str | dict | None, values: dict[str, Any]) -> str | None:
    """Fill a question text's placeholders from its evidence values.

    Raises ``KeyError`` for a name with no evidence and ``ValueError`` for
    a format spec the value cannot satisfy, so a template that cannot be
    rendered is an error rather than a silently unfilled sentence.
    """
    if text is None:
        return text
    if isinstance(text, dict):
        text = select_branch(text, values)
    if "{" not in text:
        return text
    return _FORMATTER.vformat(text, (), values)


def get_evidence_kind(ev: dict) -> str | None:
    """The kind of an evidence entry, or None for a plain file cited by path.

    An entry with no ``kind``, or a null one, is a plain file, unless it has
    a ``key`` or ``values``, which is how a ``result`` used to be written
    before it had to say so.
    """
    kind = ev.get("kind")
    if kind is not None and kind != "":
        return str(kind)
    if ev.get("key") is not None or ev.get("values") is not None:
        return "result"
    return None


def parse_lines(lines: Any) -> tuple[int, int]:
    """The first and last line a ``lines`` field cites, e.g., ``8`` or
    ``"8-12"``, or with an en dash, 1-based and inclusive.

    Raises ``ValueError`` if it's neither a line nor a range of them.
    """
    match = (
        None
        if isinstance(lines, bool)
        else re.fullmatch(r"\s*(\d+)\s*(?:[-–]\s*(\d+)\s*)?", str(lines))
    )
    if match is None:
        raise ValueError(
            f"lines must be a line number or a range, e.g., 8 or '8-12', "
            f"not {lines!r}"
        )
    first = int(match.group(1))
    last = int(match.group(2) or first)
    if first < 1 or last < first:
        raise ValueError(
            f"lines {lines!r} must start at 1 or later and not run backward"
        )
    return first, last


def format_lines(lines: Any) -> str:
    """``lines`` as prose, e.g., "line 8" or "lines 8–12", with an en
    dash."""
    first, last = parse_lines(lines)
    return f"line {first}" if first == last else f"lines {first}–{last}"


def is_value_evidence(ev: dict) -> bool:
    """Whether an entry points at one value: ``value``, or the deprecated
    ``result`` with a ``key``."""
    kind = get_evidence_kind(ev)
    return kind == "value" or (kind == "result" and bool(ev.get("key")))


def evidence_name(ev: dict) -> str | None:
    return ev.get("name") or ev.get("key")


def named_keys(ev: dict) -> dict[str, str]:
    """The values an entry cites, as a map of name to key.

    One for ``value`` evidence, or a ``result`` with a key, and one per
    entry for a ``result`` with ``values``.
    """
    if is_value_evidence(ev):
        name = evidence_name(ev)
        return {name: ev["key"]} if name else {}
    values = ev.get("values")
    if get_evidence_kind(ev) == "result" and isinstance(values, dict):
        return {str(n): str(k) for n, k in values.items()}
    return {}


TEMPLATED_FIELDS = ("hypothesis", "approach", "answer", "notes")


def render_question(
    question: str | dict,
    ck_info: dict | None = None,
    wdir: str | None = None,
    strict: bool = False,
) -> str | dict:
    """A copy of a question with its templates filled from the evidence.

    A placeholder that cannot be filled is left as written rather than
    raising, since this is for display; ``check_questions`` is where a
    broken template is an error. With ``strict``, an unreadable value or
    an unfillable placeholder raises instead, for output such as a paper
    where a literal ``{name}`` would be printed as though it were prose.
    """
    if isinstance(question, str):
        return question
    wdir = wdir or os.getcwd()
    values: dict[str, Any] = {}
    for ev in question.get("evidence") or []:
        keys = named_keys(ev)
        if not keys:
            continue
        try:
            git_ref = _declared_git_ref(ev)
            if git_ref is None:
                data = read_evidence_file(os.path.join(wdir, ev["path"]))
            else:
                # Pinned, so read as it was there
                import calkit.git

                repo = calkit.git.get_repo(wdir)
                text = _read_at_ref(repo, git_ref, ev["path"], wdir)
                if text is None:
                    raise FileNotFoundError(f"not found at {git_ref}")
                data = parse_evidence_text(text, ev["path"])
        except Exception as e:
            if strict:
                raise ValueError(f"Can't read {ev['path']}: {e}") from e
            continue
        for name, key in keys.items():
            try:
                values[name] = resolve_key(data, key)
            except Exception as e:
                if strict:
                    raise ValueError(
                        f"Can't read value {name!r} from {ev['path']}: {e}"
                    ) from e
    out = dict(question)
    for field in TEMPLATED_FIELDS:
        try:
            out[field] = render(out.get(field), values)
        except (KeyError, ValueError, IndexError) as e:
            if strict:
                raise ValueError(
                    f"Can't render the {field} of question "
                    f"{question.get('question')!r}: {e}"
                ) from e
    if out.get("evidence"):
        rendered_evidence = []
        for ev in out["evidence"]:
            ev = dict(ev)
            try:
                ev["explanation"] = render(ev.get("explanation"), values)
            except (KeyError, ValueError, IndexError):
                pass
            rendered_evidence.append(ev)
        out["evidence"] = rendered_evidence
    return out


#: The parts of a question a document can quote.
LATEX_FIELDS = ("question", "hypothesis", "approach", "answer", "notes")


def latex_values(ck_info: dict, wdir: str | None = None) -> dict[str, str]:
    """Every question's rendered text, keyed for a document to quote.

    Each field is keyed ``<name>.<field>``, where the name is the question's
    1-based position and, when it has one, also its ``name``, which survives
    reordering where the position does not. Rendering is strict, so a
    template that cannot be filled is an error here rather than a literal
    placeholder in a paper.

    Parameters
    ----------
    ck_info : dict
        The project's ``calkit.yaml`` content.
    wdir : str, optional
        Directory evidence paths are relative to.

    Returns
    -------
    dict of str to str
        Rendered text by key, e.g., ``{"staging.answer": "Yes..."}``.

    Raises
    ------
    ValueError
        If two questions share a name, a name is a number, or a template
        cannot be rendered.
    """
    out: dict[str, str] = {}
    seen: set[str] = set()
    for position, question in enumerate(ck_info.get("questions") or [], 1):
        rendered = render_question(question, ck_info, wdir=wdir, strict=True)
        fields: dict[str, Any] = (
            {"question": rendered}
            if isinstance(rendered, str)
            else {f: rendered.get(f) for f in LATEX_FIELDS}
        )
        names = [str(position)]
        qname = question.get("name") if isinstance(question, dict) else None
        if qname:
            if str(qname).isdigit():
                raise ValueError(
                    f"Question name {qname!r} can't be a number, since "
                    "questions are also addressed by position"
                )
            if qname in seen:
                raise ValueError(f"Two questions have the name {qname!r}")
            seen.add(qname)
            names.append(qname)
        for name in names:
            for field, text in fields.items():
                if text is not None:
                    out[f"{name}.{field}"] = " ".join(str(text).split())
    return out


def evidence_paths(ck_info: dict) -> list[str]:
    """Every path the project's questions cite as evidence."""
    paths = {
        ev["path"]
        for question in ck_info.get("questions") or []
        if isinstance(question, dict)
        for ev in question.get("evidence") or []
        if ev.get("path")
    }
    return sorted(paths)


def expand_questions_stages(ck_info: dict) -> dict:
    """Give each ``questions-to-latex`` stage the files its output reads.

    Its text comes from ``calkit.yaml``, which the stage depends on through
    its part of it, and its numbers from the evidence files, so the stage
    has to rerun when either changes. The evidence is listed once here,
    from the questions themselves, rather than repeated by hand in the
    stage.
    """
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    if not any(
        isinstance(st, dict) and st.get("kind") == "questions-to-latex"
        for st in stages.values()
    ):
        return ck_info
    derived = evidence_paths(ck_info)
    expanded = {}
    for name, stage in stages.items():
        if (
            isinstance(stage, dict)
            and stage.get("kind") == "questions-to-latex"
        ):
            stage = dict(stage)
            declared = list(stage.get("inputs") or [])
            stage["inputs"] = declared + [
                p for p in derived if p not in declared
            ]
        expanded[name] = stage
    out = dict(ck_info)
    out["pipeline"] = {**ck_info["pipeline"], "stages": expanded}
    return out


def stage_for_path(path: str, ck_info: dict) -> str | None:
    """The stage that produces ``path``, counting the files a stage makes
    without listing them as outputs: a Markdown stage's target and a LaTeX
    or Typst stage's PDF."""
    from calkit.models.pipeline import LatexStage, TypstStage
    from calkit.pipeline import get_stage_for_output

    def implicit_output(st: dict) -> str | None:
        if st.get("kind") == "markdown":
            return st.get("target_path")
        try:
            if st.get("kind") == "latex":
                return LatexStage.model_validate(st).pdf_path
            if st.get("kind") == "typst":
                return TypstStage.model_validate(st).resolved_output_path
        except Exception:
            return None
        return None

    stage = get_stage_for_output(path, ck_info)
    if stage is not None:
        return stage
    target = posixpath.normpath(Path(path).as_posix())
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for name, st in stages.items():
        out = implicit_output(st) if isinstance(st, dict) else None
        if out and target == posixpath.normpath(
            posixpath.join(st.get("wdir") or "", Path(out).as_posix())
        ):
            return str(name)
    return None


def question_stages(question: str | dict, ck_info: dict) -> list[str]:
    """The pipeline stages behind a question's evidence, upstream first.

    Read from ``calkit.yaml`` alone, following each stage's inputs to the
    stages that produce them, so it costs nothing to show alongside the
    question and can't disagree with the pipeline it's derived from.
    """

    def visit(name: str, seen: set[str]) -> None:
        if name in order or name in seen or name not in stages:
            return
        seen.add(name)
        for i in stages[name].get("inputs") or []:
            if isinstance(i, dict) and i.get("from_stage_outputs"):
                # One item's outputs can be named, like 'stage@item'
                upstream = i["from_stage_outputs"].split("@")[0]
            else:
                # Relative to the stage's wdir, like its other paths
                path = i if isinstance(i, str) else (i or {}).get("path")
                if path:
                    path = posixpath.join(stages[name].get("wdir") or "", path)
                upstream = stage_for_path(path, ck_info) if path else None
            if upstream:
                visit(upstream, seen)
        order.append(name)

    if isinstance(question, str):
        return []
    stages = {
        name: st
        for name, st in (
            (ck_info.get("pipeline") or {}).get("stages") or {}
        ).items()
        if isinstance(st, dict)
    }
    order: list[str] = []
    for ev in question.get("evidence") or []:
        path = ev.get("path") if isinstance(ev, dict) else None
        stage = stage_for_path(path, ck_info) if path else None
        if stage:
            visit(stage, set())
    return order


# -- history -------------------------------------------------------------


def _load_calkit_yaml_text(text: str) -> dict:
    """Parse a historical ``calkit.yaml``.

    PyYAML rather than the round-trip parser: none of this is written back,
    and history is read a commit at a time, where the round-trip parser's
    comment and formatting bookkeeping is most of the cost.
    """
    import yaml

    from calkit.core import _load_yaml_readonly

    try:
        loaded = _load_yaml_readonly(text)
    except yaml.YAMLError:
        # A revision whose calkit.yaml uses something PyYAML refuses is
        # still worth reading; the round-trip parser is more forgiving
        loaded = calkit.ryaml.load(io.StringIO(text))
    return loaded if isinstance(loaded, dict) else {}


class _MemoizedRepo:
    """A repo whose ``git`` calls are run once per distinct set of arguments.

    Checking questions asks the same few things of Git over and over, e.g.,
    whether a results file is tracked and what it held at the commit an
    answer was written, once for every value cited from it. Nothing a check
    asks changes while it runs, so each is a subprocess only the first time.
    """

    def __init__(self, repo: Any) -> None:
        self._repo = repo
        self._memo: dict[tuple, tuple[bool, Any]] = {}

    def __getattr__(self, name: str) -> Any:
        return getattr(self._repo, name)

    @property
    def git(self) -> Any:
        repo = self

        class _Git:
            def __getattr__(self, cmd: str) -> Any:
                def call(*args: str) -> Any:
                    key = (cmd, args)
                    if key not in repo._memo:
                        try:
                            result = getattr(repo._repo.git, cmd)(*args)
                            repo._memo[key] = (True, result)
                        except Exception as e:
                            repo._memo[key] = (False, e)
                    ok, value = repo._memo[key]
                    if not ok:
                        raise value
                    return value

                return call

        return _Git()


class CalkitYamlHistory:
    """``calkit.yaml`` as it was at each commit, read once and shared.

    Finding the commit a question was last edited at walks the file's
    history until the question differs, and every question walks the same
    history. Without this each of them re-runs ``git show`` and re-parses
    the same revisions: with Q questions and C commits that is Q x C
    subprocesses to answer C commits' worth of history, which is what made
    checking a handful of questions take double-digit seconds.
    """

    def __init__(self, repo: Any, wdir: str, ref: str | None = None) -> None:
        self.repo = repo
        #: Where history is read back from; None for HEAD
        self.ref = ref
        self.rel = os.path.relpath(
            os.path.join(wdir, CALKIT_YAML), str(repo.working_dir)
        ).replace(os.sep, "/")
        self._shas: list[str] | None = None
        self._parents: dict[str, list[str]] = {}
        self._parsed: dict[str, dict | None] = {}

    @property
    def shas(self) -> list[str]:
        """Commits that touched the file, newest first."""
        if self._shas is None:
            self._shas = []
            try:
                # With --parents, each commit's parents are the nearest
                # ones that also touched the file
                args = ["--parents", "--format=%H %P"]
                lines = str(
                    self.repo.git.log(
                        *args,
                        *([self.ref] if self.ref else []),
                        "--",
                        self.rel,
                    )
                ).splitlines()
            except Exception:
                lines = []
            for line in lines:
                sha, *parents = line.split()
                self._shas.append(sha)
                self._parents[sha] = parents
        return self._shas

    def parents(self, sha: str) -> list[str]:
        """The commits before ``sha`` that touched the file, nearest first."""
        if self._shas is None:
            self.shas
        return self._parents.get(sha, [])

    def at(self, sha: str) -> dict | None:
        """The file as of one commit, or None if it can't be read.

        Read straight out of the object database rather than by shelling
        out to ``git show`` per commit, which is twenty times the cost for
        the same bytes.
        """
        if sha not in self._parsed:
            try:
                blob = self.repo.rev_parse(f"{sha}:{self.rel}")
                text = blob.data_stream.read().decode("utf-8", "replace")
                self._parsed[sha] = _load_calkit_yaml_text(text)
            except Exception:
                self._parsed[sha] = None
        return self._parsed[sha]


def _find_question(ck_info: dict, text: str) -> dict | None:
    for q in ck_info.get("questions", []) or []:
        if isinstance(q, dict) and _content(q.get("question")) == _content(
            text
        ):
            return q
    return None


def _plain(value: Any) -> Any:
    """Plain Python containers, so versions loaded by ruamel compare by
    content rather than by comment-bearing wrapper type."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    # One loader reads a date as a date and another, or a quoted one, as a
    # string, and a review written either way is the same review
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    return value


#: The fields of a question, its evidence, and its sign-offs that are prose
_PROSE_FIELDS = (
    "question",
    "hypothesis",
    "approach",
    "answer",
    "notes",
    "explanation",
)


def _content(value: Any) -> Any:
    """Like ``_plain``, but with prose compared by its words.

    A line break is a space in Markdown, so rewrapping a question, or
    writing it as a literal or folded block instead, doesn't change what
    it says. A blank line still does, since it starts a new paragraph.

    Only the prose fields are compared this way, and a string on its own,
    which is taken for prose. The rest, e.g., an evidence ``key`` or
    ``path``, picks something out, so its whitespace can matter.
    """

    def words(value: Any, prose: bool) -> Any:
        if isinstance(value, dict):
            return {
                k: words(v, prose or k in _PROSE_FIELDS)
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [words(v, prose) for v in value]
        if prose and isinstance(value, str):
            paragraphs = re.split(r"\n[ \t]*\n\s*", value.strip())
            return "\n\n".join(" ".join(p.split()) for p in paragraphs)
        return value

    return words(_plain(value), isinstance(value, str))


def question_commit(
    question: dict,
    repo: Any,
    wdir: str,
    history: CalkitYamlHistory | None = None,
) -> str | None:
    """The commit at which ``question`` last changed.

    Walks ``calkit.yaml``'s history back from HEAD while the question's
    entry is identical to the working tree's, and returns the oldest such
    commit. None means the working tree's version is not committed yet,
    or the file has no history.

    ``history`` is shared across questions when there is more than one, so
    each revision is read and parsed once rather than once per question.
    """
    if history is None:
        history = CalkitYamlHistory(repo, wdir)
    text = question.get("question", "")
    current = _content(question)
    found: str | None = None
    for sha in history.shas:
        old = history.at(sha)
        if old is None:
            break
        old_q = _find_question(old, text)
        if old_q is None or _content(old_q) != current:
            break
        found = sha
    return found


SIGN_OFF_FIELDS = ("verifications", "validations")
#: What a validation vouches for is the claim, not its bookkeeping
_NOT_VALIDATED = ("name", "notes", *SIGN_OFF_FIELDS)


def _stage_wdirs(ck_info: dict) -> dict[str, str]:
    """Each stage's ``wdir``, which ``dvc.lock`` paths are relative to but
    which it doesn't record."""
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    return {
        str(name): str(st.get("wdir") or "")
        for name, st in stages.items()
        if isinstance(st, dict)
    }


def _lock_hash(
    lock_text: str,
    path: str,
    stage_wdirs: dict[str, str] | None = None,
    exact: bool = False,
) -> str | None:
    """The hash ``dvc.lock`` records for an output path, relative to the
    project, if any.

    ``dvc.lock`` records a directory output with one hash for the whole
    directory, not one per file, so a file inside one gets the directory's
    hash, unless ``exact``. Change detection for that file is then as coarse
    as the directory: any file in it changing counts.
    """
    from calkit.pipeline import get_calkit_stage_name

    try:
        lock = _load_calkit_yaml_text(lock_text)
    except Exception:
        return None
    target = posixpath.normpath(Path(path).as_posix())
    containing: tuple[int, str | None] | None = None
    for name, stage in (lock.get("stages") or {}).items():
        stage_wdir = (stage_wdirs or {}).get(
            get_calkit_stage_name(str(name)), ""
        )
        for out in (stage or {}).get("outs") or []:
            if not isinstance(out, dict) or not out.get("path"):
                continue
            out_path = posixpath.normpath(
                posixpath.join(stage_wdir, str(out["path"]))
            )
            hash_ = str(out.get("md5") or out.get("hash") or "") or None
            if target == out_path:
                return hash_
            if (
                not exact
                and out_path != "."
                and target.startswith(out_path + "/")
                and (containing is None or len(out_path) > containing[0])
            ):
                containing = (len(out_path), hash_)
    return containing[1] if containing else None


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    return repr(value) if isinstance(value, str) else str(value)


def _values_equal(a: Any, b: Any) -> bool:
    """Equality that ignores the last bits of a float, so a change of BLAS
    or accumulation order does not count as the evidence changing."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b or abs(a - b) <= 1e-9 * max(abs(a), abs(b))
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(
            _values_equal(x, y) for x, y in zip(a, b)
        )
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(
            _values_equal(a[k], b[k]) for k in a
        )
    return bool(a == b)


def _read_lock(repo: Any, wdir: str, ref: str | None) -> str | None:
    """``dvc.lock`` at ``ref``, or in the working tree if None."""
    if ref is None:
        try:
            with open(os.path.join(wdir, "dvc.lock"), encoding="utf-8") as f:
                return f.read()
        except OSError:
            return None
    return _read_at_ref(repo, ref, "dvc.lock", wdir)


def evidence_change(
    path: str,
    since: str,
    repo: Any,
    wdir: str,
    key: str | None = None,
    current: Any = None,
    ref: str | None = None,
    stage_wdirs: dict[str, str] | None = None,
) -> str | None:
    """How ``path`` has changed since commit ``since``, or None if it has
    not.

    Changed as of ``ref``, or of the working tree if None, in which case a
    ``key``'s ``current`` value is passed in rather than read.
    ``stage_wdirs`` locates ``dvc.lock``'s paths, as from
    :func:`_stage_wdirs`.

    For a value in a Git-tracked results file the comparison is made on
    the value itself, read from the file as it was at ``since``: a results
    file gains keys and moves other numbers all the time, and none of that
    touches an answer that cites a different key. Other Git-tracked paths
    are asked directly. DVC-tracked ones are compared by the hash
    ``dvc.lock`` (or the path's ``.dvc`` file) recorded at that commit and
    now, which is the only record there is of a file Git does not hold.
    """
    root = str(repo.working_dir)
    rel = os.path.relpath(os.path.join(wdir, path), root).replace(os.sep, "/")
    short = since[:7]
    until = ref or "HEAD"

    def is_tracked(p: str) -> bool:
        try:
            if ref is not None:
                return bool(str(repo.git.ls_tree(ref, "--", p)).strip())
            return bool(str(repo.git.ls_files("--", p)).strip())
        except Exception:
            return False

    tracked = is_tracked(rel)
    if tracked and key is not None and ref is not None:
        try:
            current = resolve_key(
                parse_evidence_text(str(repo.git.show(f"{ref}:{rel}")), rel),
                key,
            )
        except KeyError:
            return f"{key} no longer exists in {rel}"
        except Exception:
            return f"{rel} could not be read"
    if tracked and key is not None:
        try:
            old_text = str(repo.git.show(f"{since}:{rel}"))
        except Exception:
            return f"{rel} did not exist at {short}"
        ext = os.path.splitext(rel)[1].lower()
        try:
            old_data = (
                json.loads(old_text)
                if ext == ".json"
                else calkit.ryaml.load(io.StringIO(old_text))
            )
            old = resolve_key(old_data, key)
        except KeyError:
            return f"{key} did not exist in {rel} at {short}"
        except Exception:
            return f"{rel} could not be read at {short}"
        if _values_equal(old, current):
            return None
        return f"{key} was {_fmt(old)} at {short}, now {_fmt(current)}"
    if tracked:
        commits = str(
            repo.git.rev_list(f"{since}..{until}", "--", rel)
        ).split()
        if commits:
            return f"changed in {len(commits)} commit(s) since {short}"
        if (
            ref is None
            and str(repo.git.diff("HEAD", "--name-only", "--", rel)).strip()
        ):
            return "modified in the working tree"
        return None
    pointer = rel + ".dvc"
    try:
        if is_tracked(pointer):
            commits = str(
                repo.git.rev_list(f"{since}..{until}", "--", pointer)
            ).split()
            if commits:
                return f"{pointer} changed since {short}"
            return None
    except Exception:
        pass
    lock_rel = os.path.relpath(os.path.join(wdir, "dvc.lock"), root).replace(
        os.sep, "/"
    )
    try:
        old = _lock_hash(
            str(repo.git.show(f"{since}:{lock_rel}")), path, stage_wdirs
        )
    except Exception:
        old = None
    new_lock = _read_lock(repo, wdir, ref)
    new = (
        _lock_hash(new_lock, path, stage_wdirs)
        if new_lock is not None
        else None
    )
    if old != new and (old or new):
        return f"hash in dvc.lock changed since {short}"
    return None


# -- checks --------------------------------------------------------------


def _find_latex_sources(pdf_path: str, ck_info: dict, wdir: str) -> list[str]:
    """The ``.tex`` files that could carry a label for a built PDF.

    Found through the LaTeX stage that produces the PDF: its target and every
    ``.tex`` beside or below it, since documents are commonly split with
    ``\\input``.
    """
    from calkit.pipeline import get_stage_for_output

    stage_name = get_stage_for_output(pdf_path, ck_info)
    stages = ck_info.get("pipeline", {}).get("stages", {})
    stage = stages.get(stage_name) if stage_name else None
    if not isinstance(stage, dict) or stage.get("kind") != "latex":
        return []
    target = stage.get("target_path")
    if not target:
        return []
    root = os.path.join(wdir, os.path.dirname(target))
    return sorted(glob.glob(os.path.join(root, "**", "*.tex"), recursive=True))


def _check_publication_label(
    ev: dict, ck_info: dict, wdir: str
) -> tuple[EvidenceStatus, str | None]:
    label = ev.get("label")
    if not label:
        return "ok", None
    sources = _find_latex_sources(ev["path"], ck_info, wdir)
    if not sources:
        return "skipped", (
            f"label {label!r} not checked: no LaTeX stage produces {ev['path']}"
        )
    pattern = re.compile(r"\\label\{" + re.escape(label) + r"\}")
    for src in sources:
        with open(src, encoding="utf-8", errors="replace") as f:
            if pattern.search(f.read()):
                return "ok", None
    return "error", (
        f"label {label!r} not found in {len(sources)} LaTeX source file(s) "
        f"under {os.path.dirname(sources[0])}"
    )


def _is_attributed(
    path: str,
    stage: str | None,
    ck_info: dict,
    wdir: str,
    computed: bool = False,
) -> bool:
    """Whether the project says where an evidence path came from.

    A pipeline stage is the strong form, in ``calkit.yaml`` or, for a
    stage Calkit did not compile, in ``dvc.lock``. Failing that, the path
    may be declared as an artifact that records an import or a person,
    which is what :func:`calkit.provenance.has_provenance` reads---an
    imported dataset or a hand-drawn schematic is accounted for even
    though there is nothing upstream to point at. With ``computed``, a
    person doesn't count, since a number someone typed into a file is
    still a magic number.
    """
    from calkit.provenance import has_provenance

    if stage is not None:
        return True
    try:
        with open(os.path.join(wdir, "dvc.lock"), encoding="utf-8") as f:
            if _lock_hash(f.read(), path, _stage_wdirs(ck_info)) is not None:
                return True
    except OSError:
        pass
    for artifacts in ck_info.values():
        if not isinstance(artifacts, list):
            continue
        for artifact in artifacts:
            if (
                isinstance(artifact, dict)
                and artifact.get("path") == path
                and (
                    artifact.get("stage") is not None
                    or artifact.get("imported_from") is not None
                    if computed
                    else has_provenance(artifact)
                )
            ):
                return True
    return False


def _declared_git_ref(ev: dict) -> str | None:
    """The ``git_ref`` an evidence entry declares, as a string.

    calkit.yaml is hand-written, and YAML reads an all-digit short SHA as an
    int. That's still a ref, so coerce rather than refusing it.
    """
    git_ref = ev.get("git_ref")
    if git_ref is None or git_ref == "":
        return None
    return git_ref if isinstance(git_ref, str) else str(git_ref)


def _read_at_ref(
    repo: Any, git_ref: str, path: str, wdir: str = "."
) -> str | None:
    """The text of ``path``, relative to ``wdir``, at ``git_ref``, or None if
    it isn't there.
    """
    # The project can be a subproject, and Git reads paths from the root
    rel = os.path.relpath(os.path.join(wdir, path), repo.working_dir)
    try:
        return str(repo.git.show(f"{git_ref}:{Path(rel).as_posix()}"))
    except Exception:
        return None


def _lines_problem(lines: str, text: str) -> str | None:
    """Why ``lines`` can't be found in ``text``, if they can't."""
    try:
        first, last = parse_lines(lines)
    except ValueError as e:
        return str(e)
    n_lines = len(text.splitlines())
    if last > n_lines:
        return (
            f"{format_lines(lines)} cited, but the file has only {n_lines} "
            f"line{'s' if n_lines != 1 else ''}"
        )
    return None


def check_pinned_evidence(
    out: EvidenceCheck,
    ev: dict,
    repo: Any,
    wdir: str,
    stage_wdirs: dict[str, str] | None = None,
) -> EvidenceCheck:
    """Check evidence pinned to a Git ref, at that ref.

    A pin is a claim about one version of an artifact, so the working tree
    and the current pipeline have nothing to say about it -- only whether
    the ref and the path are there, and whether a cited value still reads.
    A DVC-tracked path won't be in the tree at all; the lock naming it is as
    much as can be checked without fetching the content.
    """
    git_ref = out.git_ref or ""
    if repo is None:
        out.status = "skipped"
        out.message = f"no repo to resolve {git_ref} against"
        return out
    try:
        repo.commit(git_ref)
    except Exception:
        out.status = "missing"
        out.message = f"Git ref {git_ref!r} was not found; push it or fix it"
        return out
    text = _read_at_ref(repo, git_ref, out.path, wdir)
    if text is None:
        lock = _read_at_ref(repo, git_ref, "dvc.lock", wdir)
        if (
            lock is not None
            and _lock_hash(lock, out.path, stage_wdirs, exact=True) is not None
        ):
            # Tracked by DVC at that commit: present, but its content lives
            # in storage, so a cited value or line can't be read from here.
            if named_keys(ev) or out.lines is not None:
                out.status = "skipped"
                out.message = f"DVC-tracked at {git_ref}; " + (
                    "value not read from storage"
                    if named_keys(ev)
                    else "lines not checked without its content"
                )
            return out
        if lock is not None and _lock_hash(lock, out.path, stage_wdirs):
            # The lock hashes only the directory, so whether this file was
            # in it can't be told without fetching the directory's listing
            out.status = "skipped"
            out.message = (
                f"inside a DVC-tracked directory at {git_ref}; not read from "
                "storage"
            )
            return out
        out.status = "missing"
        out.message = f"not found at {git_ref}; run the pipeline or push it"
        return out
    if out.lines is not None:
        problem = _lines_problem(out.lines, text)
        if problem:
            out.status = "error"
            out.message = f"{problem} at {git_ref}"
        return out
    if is_value_evidence(ev):
        try:
            out.current = resolve_key(
                parse_evidence_text(text, out.path), out.key or ""
            )
        except KeyError:
            out.status = "error"
            out.message = (
                f"key {out.key!r} not found in {out.path} at {git_ref}"
            )
        except Exception as e:
            out.status = "error"
            out.message = (
                f"cannot read {out.path} at {git_ref}: "
                f"{e.__class__.__name__}: {e}"
            )
    elif named_keys(ev):
        try:
            data = parse_evidence_text(text, out.path)
        except Exception as e:
            out.status = "error"
            out.message = (
                f"cannot read {out.path} at {git_ref}: "
                f"{e.__class__.__name__}: {e}"
            )
            return out
        out.values = {}
        not_found = []
        for name, value_key in named_keys(ev).items():
            try:
                out.values[name] = resolve_key(data, value_key)
            except KeyError:
                not_found.append(value_key)
        if not_found:
            out.status = "error"
            out.message = f"key(s) not found in {out.path} at {git_ref}: " + (
                ", ".join(repr(k) for k in not_found)
            )
    return out


def check_evidence(
    ev: dict,
    ck_info: dict,
    wdir: str,
    repo: Any,
    since: str | None,
    stale_stages: set[str] | None = None,
    frozen_stages: set[str] | None = None,
) -> EvidenceCheck:
    """Check one evidence entry against the working tree and history.

    ``stale_stages`` and ``frozen_stages`` are base stage names from the
    pipeline: the ones DVC would re-run, and the ones it never will because
    they're frozen or downstream of a freeze.
    """

    def change_since(check: EvidenceCheck, since: str) -> str | None:
        if check.values is not None:
            # Each value is compared on its own, as a value entry would be
            changes = [
                evidence_change(
                    check.path,
                    since,
                    repo,
                    wdir,
                    key=value_key,
                    current=check.values[name],
                    stage_wdirs=stage_wdirs,
                )
                for name, value_key in named_keys(ev).items()
            ]
            return "; ".join(dict.fromkeys(c for c in changes if c)) or None
        return evidence_change(
            check.path,
            since,
            repo,
            wdir,
            key=check.key if is_value_evidence(ev) else None,
            current=check.current,
            stage_wdirs=stage_wdirs,
        )

    stage_wdirs = _stage_wdirs(ck_info)
    kind = get_evidence_kind(ev)
    path = ev.get("path", "")
    key = ev.get("key")
    # Only a plain file is cited at lines
    lines = ev.get("lines") if kind is None else None
    out = EvidenceCheck(
        kind=kind,
        path=path,
        key=key,
        lines=None if lines is None else str(lines),
        name=evidence_name(ev) if is_value_evidence(ev) else None,
        status="ok",
        # A document may also be a Markdown stage's target
        stage=stage_for_path(path, ck_info) if path else None,
        git_ref=_declared_git_ref(ev),
    )
    if not path:
        out.status = "error"
        out.message = "evidence has no path"
        return out
    if out.git_ref is not None:
        return check_pinned_evidence(out, ev, repo, wdir, stage_wdirs)
    if not os.path.exists(os.path.join(wdir, path)):
        out.status = "missing"
        out.message = "path does not exist; run the pipeline or pull"
        return out
    if out.lines is not None:
        # Lines that are no longer there mean the citation has rotted
        try:
            with open(
                os.path.join(wdir, path), encoding="utf-8", errors="replace"
            ) as f:
                problem = _lines_problem(out.lines, f.read())
        except OSError as e:
            problem = f"cannot read {path}: {e.__class__.__name__}: {e}"
        if problem:
            out.status = "error"
            out.message = problem
            return out
    if kind == "publication":
        out.status, out.message = _check_publication_label(ev, ck_info, wdir)
        return out
    if kind == "value" and not key:
        out.status = "error"
        out.message = "value evidence needs a key"
        return out
    if kind == "result" and key and "values" in ev:
        out.status = "error"
        out.message = "a result takes 'values' or 'key', not both"
        return out
    if is_value_evidence(ev):
        try:
            out.current = resolve_key(
                read_evidence_file(os.path.join(wdir, path)), key or ""
            )
        except KeyError:
            out.status = "error"
            out.message = f"key {key!r} not found in {path}"
            return out
        except Exception as e:
            out.status = "error"
            out.message = f"cannot read {path}: {e.__class__.__name__}: {e}"
            return out
        if kind == "result":
            out.message = "a result with a key is a value; use kind: value"
    elif kind == "result" and "values" in ev:
        if not isinstance(ev["values"], dict) or not ev["values"]:
            out.status = "error"
            out.message = "values must map each name to a key"
            return out
        try:
            data = read_evidence_file(os.path.join(wdir, path))
        except Exception as e:
            out.status = "error"
            out.message = f"cannot read {path}: {e.__class__.__name__}: {e}"
            return out
        out.values = {}
        not_found = []
        for name, value_key in named_keys(ev).items():
            try:
                out.values[name] = resolve_key(data, value_key)
            except KeyError:
                not_found.append(value_key)
        if not_found:
            out.status = "error"
            out.message = f"key(s) not found in {path}: " + ", ".join(
                repr(k) for k in not_found
            )
            return out
    if since is not None and repo is not None:
        change = change_since(out, since)
        if change:
            out.status = "changed"
            # Not overwritten: a deprecated entry that also changed is
            # still worth migrating, and the hint is the only place it is
            # said
            out.message = "; ".join(filter(None, [out.message, change]))
    base = (out.stage or "").split("@")[0]
    # A Markdown stage runs as sub-stages named after it, e.g., 'doc/analyze'
    stale_hit, frozen_hit = (
        any(n == base or n.startswith(base + "/") for n in names or ())
        for names in (stale_stages, frozen_stages)
    )
    if out.status in ("ok", "changed") and base:
        if stale_hit:
            out.status = "stale"
            out.message = "; ".join(
                filter(
                    None,
                    [
                        out.message,
                        f"stage '{base}' is out of date; run the pipeline",
                    ],
                )
            )
        elif frozen_hit:
            out.status = "frozen"
            out.message = "; ".join(
                filter(
                    None,
                    [
                        out.message,
                        f"stage '{base}' is frozen, or downstream of one, "
                        "and no longer matches dvc.lock, so it won't be "
                        "rerun; cite a git_ref to pin which version this is",
                    ],
                )
            )
    if (
        out.status in ("ok", "changed")
        and (
            is_value_evidence(ev)
            or out.values is not None
            or kind == "document"
        )
        and not _is_attributed(path, out.stage, ck_info, wdir, computed=True)
    ):
        out.status = "error"
        out.message = (
            "no pipeline stage computes this value, so nothing can show "
            "where the number came from or keep it current; produce the file "
            "with a stage, or declare it with 'imported_from' if another "
            "project computed it"
            if kind != "document"
            else "no pipeline stage builds this document, so nothing checks "
            "what it says against the results; build it with a Markdown "
            "stage, or declare it with 'imported_from' if another project "
            "produced it"
        )
        # A Quarto source is only evidence once rendered, so point there
        for name, stage in (
            ck_info.get("pipeline", {}).get("stages") or {}
        ).items():
            if (
                kind == "document"
                and isinstance(stage, dict)
                and stage.get("kind") == "quarto"
                and stage.get("target_path") == path
            ):
                rendered = [
                    o.get("path") if isinstance(o, dict) else o
                    for o in stage.get("outputs") or []
                ]
                out.message = (
                    f"this is the source Quarto stage '{name}' renders; cite "
                    "what it renders instead"
                    + (f", e.g., {rendered[0]}" if rendered else "")
                )
    elif out.status == "ok" and not _is_attributed(
        path, out.stage, ck_info, wdir
    ):
        out.status = "unattributed"
        out.message = (
            "nothing says where this came from; produce it with a pipeline "
            "stage, or record it under figures, datasets, or publications "
            "with 'imported_from' or 'created_by'"
        )
    return out


def check_sign_offs(
    question: dict,
    ck_info: dict,
    wdir: str,
    repo: Any = None,
    history: CalkitYamlHistory | None = None,
    ref: str | None = None,
    stages: list[str] | None = None,
) -> tuple[list[SignOffCheck], list[SignOffCheck]]:
    """Check a question's verifications and validations.

    Each is checked against the project as of the commit that added it, up
    to ``ref``, or the working tree if None, where ``question`` and
    ``ck_info`` are read from. Without a repo they're left unchecked.
    """
    from calkit.models.io import PART_INPUTS
    from calkit.models.pipeline import Pipeline
    from calkit.pipeline import get_calkit_stage_name

    def validated_part(q: dict) -> dict:
        return {
            k: v for k, v in _content(q).items() if k not in _NOT_VALIDATED
        }

    def lock_stages(lock_text: str | None) -> dict[str, dict]:
        # Including each item of a stage that iterates
        assert stages is not None
        try:
            lock = _load_calkit_yaml_text(lock_text or "")
        except Exception:
            return {}
        return {
            str(k): v
            for k, v in (lock.get("stages") or {}).items()
            if isinstance(v, dict) and get_calkit_stage_name(str(k)) in stages
        }

    def sign_off_commit(
        sign_off: dict, field: str
    ) -> tuple[str | None, dict | None, dict | None]:
        # The commit that added the sign-off, with the question and the
        # whole calkit.yaml as they were then. The question is found by the
        # sign-off it carries rather than its text, so an edit afterward
        # still finds what was signed off on; among several carrying an
        # identical one, the same name, then the same text, wins.
        hist = history
        assert hist is not None
        target = _content(sign_off)
        wanted = _content(question)

        def signed_at(sha: str) -> tuple[dict, dict] | None:
            old = hist.at(sha)
            candidates = [
                q
                for q in (old or {}).get("questions") or []
                if isinstance(q, dict)
                and target in _content(q.get(field) or [])
            ]
            if old is None or not candidates:
                return None
            signed = next(
                (
                    q
                    for key in ("name", "question")
                    if wanted.get(key)
                    for q in candidates
                    if _content(q).get(key) == wanted[key]
                ),
                candidates[0],
            )
            return signed, old

        # Back through parents rather than by date, so one added on a
        # branch is found where it was added, not at the merge, and what
        # the branch hadn't seen counts as changed since
        found: tuple[str | None, dict | None, dict | None] = (None, None, None)
        sha = hist.shas[0] if hist.shas else None
        hit = signed_at(sha) if sha is not None else None
        while sha is not None and hit is not None:
            found = (sha, *hit)
            parent_hits = ((p, signed_at(p)) for p in hist.parents(sha))
            sha, hit = next(
                ((p, h) for p, h in parent_hits if h is not None),
                (None, None),
            )
        return found

    if stages is None:
        stages = question_stages(question, ck_info)
    if repo is not None and history is None:
        history = CalkitYamlHistory(repo, wdir, ref)
    stage_wdirs = _stage_wdirs(ck_info)

    def evidence_changes(since: str) -> list[str]:
        reasons = []
        for ev in question.get("evidence") or []:
            path = ev.get("path") if isinstance(ev, dict) else None
            if not path:
                continue
            git_ref = _declared_git_ref(ev)
            ev_since, ev_ref = since, ref
            if git_ref is not None:
                # A commit can't move, but a branch or tag can, so compare
                # where it points now with where it pointed at the sign-off
                try:
                    resolved = str(
                        repo.git.rev_parse(f"{git_ref}^{{commit}}")
                    ).strip()
                except Exception:
                    # A ref that doesn't resolve fails on its own
                    continue
                if re.fullmatch(r"[0-9a-f]{7,40}", git_ref) and (
                    resolved.startswith(git_ref)
                ):
                    continue
                signed_at = str(repo.git.show("-s", "--format=%cI", since))
                then = str(
                    repo.git.rev_list(
                        "-1", f"--before={signed_at.strip()}", resolved
                    )
                ).strip()
                if not then:
                    reasons.append(
                        f"{path}: {git_ref} has no commits from before it"
                    )
                    continue
                ev_since, ev_ref = then, resolved
            keys = (
                [ev["key"]]
                if is_value_evidence(ev) and ev.get("key")
                else list(named_keys(ev).values())
            )
            data: Any = None
            if keys and ev_ref is None:
                try:
                    data = read_evidence_file(os.path.join(wdir, path))
                except Exception:
                    # Missing or broken evidence fails on its own
                    continue
            changes = []
            for key in keys or [None]:
                current = None
                if key is not None and data is not None:
                    try:
                        current = resolve_key(data, key)
                    except KeyError:
                        continue
                changes.append(
                    evidence_change(
                        path,
                        ev_since,
                        repo,
                        wdir,
                        key=key,
                        current=current,
                        ref=ev_ref,
                        stage_wdirs=stage_wdirs,
                    )
                )
            change = "; ".join(dict.fromkeys(c for c in changes if c))
            if change:
                reasons.append(f"{path}: {change}")
        return reasons

    def get_changed_parts(
        path: str, keys: list[str], since: str
    ) -> list[str] | None:
        """Which of a file's parts changed, or None if it can't be read,
        e.g., because it's kept with DVC."""
        rel = os.path.relpath(
            os.path.join(wdir, path), str(repo.working_dir)
        ).replace(os.sep, "/")
        try:
            versions = []
            for version in (since, ref):
                if version is None:
                    with open(os.path.join(wdir, path), "rb") as f:
                        content = f.read()
                else:
                    blob = repo.commit(version).tree / rel
                    content = blob.data_stream.read()
                versions.append(calkit.file_parts.read_source(content, path))
        except Exception:
            return None
        out = []
        for key in dict.fromkeys(keys):
            texts: list[str | None] = []
            for get_part in versions:
                try:
                    data = get_part(key)
                    texts.append(calkit.file_parts.dump(data, sort_keys=False))
                except ValueError:
                    texts.append(None)
            if None in texts or texts[0] != texts[1]:
                out.append(key)
        return out

    def get_input_parts(model: Any, info: dict) -> list[str]:
        """The parts of files a stage lists as inputs."""
        from calkit.pipeline import get_iteration_items

        if not any(isinstance(i, PART_INPUTS) for i in model.inputs):
            return []
        items: list[dict] = [{}]
        if model.iterate_over:
            items = list(
                get_iteration_items(
                    {"iterate_over": model.iterate_over},
                    params=info.get("parameters"),
                ).values()
            )
        parts = model.get_input_parts(lambda _: False, items)
        return [part for made in parts.values() for part in made]

    def stage_changes(since: str, old_q: dict, old_info: dict) -> list[str]:
        assert stages is not None
        reasons = []
        old_stages = question_stages(old_q, old_info)
        if old_stages != stages:
            reasons.append(
                f"its stages were {', '.join(old_stages) or 'none'}, "
                f"now {', '.join(stages) or 'none'}"
            )
        old_defs = (old_info.get("pipeline") or {}).get("stages") or {}
        defs = (ck_info.get("pipeline") or {}).get("stages") or {}
        for name in stages:
            if name in old_stages and _plain(old_defs.get(name)) != _plain(
                defs.get(name)
            ):
                reasons.append(f"stage {name} was redefined")
        # The code and inputs each stage reads, as its definition declares
        # them, so one that hasn't run is covered, and as dvc.lock recorded
        # them, both relative to the stage's wdir
        deps: dict[str, None] = {}
        # Keys of calkit.yaml the stages list as inputs
        keys_read: dict[str, None] = {}
        for info, wdirs in [
            (old_info, _stage_wdirs(old_info)),
            (ck_info, stage_wdirs),
        ]:
            info_defs = (info.get("pipeline") or {}).get("stages") or {}
            for name in stages:
                if not isinstance(info_defs.get(name), dict):
                    continue
                try:
                    model = Pipeline.model_validate(
                        {"stages": {name: info_defs[name]}}
                    ).stages[name]
                    declared = list(model.dvc_deps)
                    parts = get_input_parts(model, info)
                except Exception:
                    declared, parts = [], []
                for part in parts:
                    parsed = calkit.file_parts.parse_path(part)
                    if parsed is not None and parsed[0] == CALKIT_YAML:
                        keys_read[parsed[1]] = None
                    else:
                        deps[part] = None
                for dep in declared:
                    deps[posixpath.join(wdirs[name], dep)] = None
        for lock_ref in (since, ref):
            for name, entry in lock_stages(
                _read_lock(repo, wdir, lock_ref)
            ).items():
                for d in entry.get("deps") or []:
                    if isinstance(d, dict) and d.get("path"):
                        base = get_calkit_stage_name(name)
                        stage_wdir = stage_wdirs.get(base, "")
                        deps[posixpath.join(stage_wdir, str(d["path"]))] = None
        # Every sign-off is written into calkit.yaml, and what a stage reads
        # from it, its definition and the approach, is compared above, so
        # neither it nor the parts of it stages read, which Git doesn't
        # carry, are compared as evidence, and a part of another file is
        # compared as that part
        paths: dict[str, list[str] | None] = {}
        for p in deps:
            p = posixpath.normpath(p)
            source = calkit.file_parts.to_source(p)
            if source == p:
                paths[p] = None
            elif (keys := paths.setdefault(source, [])) is not None:
                parsed = calkit.file_parts.parse_path(p)
                assert parsed is not None
                keys.append(parsed[1])
        paths.pop(CALKIT_YAML, None)
        for path, keys in paths.items():
            if calkit.file_parts.parse_path(path) is not None:
                continue
            change = evidence_change(
                path, since, repo, wdir, ref=ref, stage_wdirs=stage_wdirs
            )
            if change and keys:
                changed = get_changed_parts(path, keys, since)
                if changed == []:
                    continue
                if changed and calkit.file_parts.WHOLE_FILE not in changed:
                    shown = map(calkit.file_parts.describe_key, changed)
                    path = f"{path} ({', '.join(shown)})"
            if change:
                reasons.append(f"{path}: {change}")
        # All of it changes with every sign-off
        keys_read.pop(calkit.file_parts.WHOLE_FILE, None)
        for key in (
            get_changed_parts(CALKIT_YAML, list(keys_read), since) or []
        ):
            shown_key = calkit.file_parts.describe_key(key)
            reasons.append(f"{CALKIT_YAML}: {shown_key} changed")
        return reasons

    def check(sign_off: dict, field: str) -> SignOffCheck:
        by = sign_off.get("by") or {}
        with_ai = by.get("with_ai") or []
        out = SignOffCheck(
            by=str(by.get("name") or by.get("email") or "unknown"),
            date=str(sign_off["date"]) if sign_off.get("date") else None,
            notes=sign_off.get("notes"),
            with_ai=[with_ai] if isinstance(with_ai, str) else list(with_ai),
            status="unchecked",
        )
        if repo is None or history is None:
            return out
        sha, old_q, old_info = sign_off_commit(sign_off, field)
        out.status = "current"
        out.commit = sha
        if sha is None or old_q is None or old_info is None:
            out.message = (
                "not yet committed, so it covers the working tree"
                if ref is None
                else f"not found in the history of {ref}"
            )
            return out
        if field == "validations":
            reasons = evidence_changes(sha)
            if validated_part(old_q) != validated_part(question):
                reasons.insert(0, "the question was edited after it")
        else:
            reasons = stage_changes(sha, old_q, old_info)
            if _content(old_q.get("approach")) != _content(
                question.get("approach")
            ):
                reasons.insert(0, "the approach was edited after it")
        if reasons:
            out.status = "stale"
            out.message = "; ".join(reasons)
        return out

    verifications, validations = (
        [
            check(s, field)
            for s in question.get(field) or []
            if isinstance(s, dict)
        ]
        for field in SIGN_OFF_FIELDS
    )
    return verifications, validations


def check_question(
    index: int,
    question: str | dict,
    ck_info: dict,
    wdir: str,
    repo: Any = None,
    history: CalkitYamlHistory | None = None,
    stale_stages: set[str] | None = None,
    frozen_stages: set[str] | None = None,
    check_history: bool = True,
    check_changes: bool = True,
) -> QuestionCheck:
    """Check one question, as it appears in ``calkit.yaml``."""
    if isinstance(question, str):
        return QuestionCheck(
            index=index, question=question, answered=False, status="unanswered"
        )
    answered = bool(question.get("answer"))
    evidence = question.get("evidence") or []
    checks: list[EvidenceCheck] = []
    stages = question_stages(question, ck_info)
    out = QuestionCheck(
        index=index,
        question=question.get("question", ""),
        answered=answered,
        status="no-evidence" if answered else "unanswered",
        hypothesis=bool(question.get("hypothesis")),
        approach=bool(question.get("approach")),
        stages=stages,
    )
    out.verifications, out.validations = check_sign_offs(
        question,
        ck_info,
        wdir,
        repo if check_history else None,
        history,
        stages=stages,
    )
    if not answered or not evidence:
        return out
    since = (
        question_commit(question, repo, wdir, history)
        if repo is not None and check_history and check_changes
        else None
    )
    checks = [
        check_evidence(
            ev,
            ck_info,
            wdir,
            repo,
            since,
            stale_stages=stale_stages,
            frozen_stages=frozen_stages,
        )
        for ev in evidence
    ]
    messages: list[str] = []
    # Every placeholder in the prose must name a value and format with it
    values = {c.name: c.current for c in checks if c.name is not None}
    names = [c.name for c in checks if c.name is not None]
    for c in checks:
        values.update(c.values or {})
        names += list(c.values or {})
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        messages.append(f"duplicate evidence name(s): {', '.join(dupes)}")
    texts = [question.get(f) for f in TEMPLATED_FIELDS] + [
        ev.get("explanation") for ev in evidence
    ]
    for t in texts:
        if is_conditional(t):
            messages += check_conditional(t, values)
        elif t:
            messages += _placeholder_problems(t, values)
    # Worst first, matching what the hub shows against each question: an
    # answer resting on nothing anyone can find is worse off than one
    # resting on something merely out of date.
    statuses = {c.status for c in checks}
    status: QuestionStatus = "ok"
    if "missing" in statuses:
        status = "missing"
    elif messages or "error" in statuses:
        status = "error"
    elif "stale" in statuses:
        status = "stale"
    elif "frozen" in statuses:
        status = "frozen"
    if "changed" in statuses and not out.validations:
        # Said either way, since it is the one thing here that asks for a
        # reader rather than a command. A validated question says it per
        # validation instead.
        messages.append(
            "evidence changed since the answer was last edited; worth "
            "re-reading, then editing the answer or validating it"
        )
    if since is None and repo is not None and check_history and check_changes:
        messages.append("not yet committed, so history cannot be checked")
    out.status = status
    out.commit = since
    out.message = "; ".join(messages) or None
    out.evidence = checks
    return out


def pipeline_stage_sets(
    ck_info: dict, wdir: str, check_pipeline: bool = True
) -> tuple[set[str], set[str]]:
    """The stages that are out of date, and the ones frozen out of reach.

    Best-effort: a pipeline that can't be read leaves both empty rather than
    failing the whole check, since most of what it reports doesn't depend on
    the pipeline at all.
    """
    from calkit.pipeline import (
        frozen_tainted_stage_names,
        get_downstream_stage_names,
        get_status,
    )

    if not check_pipeline:
        return set(), set()
    stale: set[str] = set()
    frozen: set[str] = set()
    # DVC never calls a frozen stage out of date, so with nothing else in the
    # pipeline, e.g., a subproject of decisions, there's nothing to ask it
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    all_frozen = all(
        isinstance(stage, dict) and stage.get("frozen")
        for stage in stages.values()
    )
    if not all_frozen:
        try:
            status = get_status(
                ck_info=ck_info,
                wdir=wdir,
                check_environments=False,
                clean_notebooks=False,
                compile_to_dvc=False,
            )
            # What reads an out-of-date stage's outputs is rebuilt with it
            stale = get_downstream_stage_names(
                {n.split("@")[0] for n in status.stale_stage_names}, wdir=wdir
            )
        except Exception:
            pass
    try:
        frozen = frozen_tainted_stage_names(ck_info=ck_info, wdir=wdir)
    except Exception:
        pass
    return stale, frozen


def check_questions(
    ck_info: dict | None = None,
    wdir: str | None = None,
    check_pipeline: bool = True,
    stale_stages: set[str] | None = None,
    frozen_stages: set[str] | None = None,
    check_history: bool = True,
    check_changes: bool = True,
    only: int | None = None,
) -> QuestionsStatus:
    """Check every question in a project against its evidence.

    ``check_pipeline`` asks DVC which stages are out of date, which is the
    slowest thing here; turning it off skips that and the frozen check with
    it, leaving the rest of the report intact. A caller that already has
    those stage sets, e.g., ``calkit status``, can pass them instead.

    ``check_history`` reads ``calkit.yaml``'s history to find evidence that
    changed after an answer was last edited, which is most of what the
    check costs once the pipeline is known; turning it off leaves every
    other check as it is. ``check_changes`` turns off just that comparison,
    still checking sign-offs, which is all listing needs.

    ``only`` checks just the question at that 1-based position, without
    subprojects.
    """
    wdir = wdir or os.getcwd()
    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir)
    try:
        repo = _MemoizedRepo(calkit.git.get_repo(wdir))
    except Exception:
        repo = None
    questions = ck_info.get("questions", []) or []
    # One reading of calkit.yaml's history, and one of the pipeline, for all
    # of them
    history = (
        CalkitYamlHistory(repo, wdir)
        if repo is not None and check_history
        else None
    )
    if stale_stages is None or frozen_stages is None:
        stale_stages, frozen_stages = pipeline_stage_sets(
            ck_info, wdir, check_pipeline
        )
    checks = [
        check_question(
            n,
            q,
            ck_info,
            wdir,
            repo,
            history,
            stale_stages=stale_stages,
            frozen_stages=frozen_stages,
            check_history=check_history,
            check_changes=check_changes,
        )
        for n, q in enumerate(questions, start=1)
        if only is None or n == only
    ]
    if only is not None:
        return QuestionsStatus(questions=checks)
    # A subproject's questions are part of what the project answers
    for subproject in ck_info.get("subprojects") or []:
        path = subproject.get("path") if isinstance(subproject, dict) else None
        if not isinstance(path, str) or not os.path.isfile(
            os.path.join(wdir, path, "calkit.yaml")
        ):
            continue
        sp_status = check_questions(
            wdir=os.path.join(wdir, path),
            check_pipeline=check_pipeline,
            check_history=check_history,
            check_changes=check_changes,
        )
        for q in sp_status.questions:
            q.project = Path(path, q.project or "").as_posix()
            checks.append(q)
    return QuestionsStatus(questions=checks)


def question_index(questions: list, ref: str) -> int:
    """The 0-based index of a question given by its 1-based position or its
    name."""
    if ref.isdigit():
        index = int(ref) - 1
        if not 0 <= index < len(questions):
            raise ValueError(
                f"There is no question {ref}; there are {len(questions)}."
            )
        return index
    for n, q in enumerate(questions):
        if isinstance(q, dict) and q.get("name") == ref:
            return n
    raise ValueError(f"No question is named {ref!r}.")


def format_letters(check: QuestionCheck) -> str:
    """The H A V V row: hypothesis, answer, verified, and validated, colored
    as the hub colors them, with a dash for each that isn't there yet."""
    import typer

    answer = {
        "unanswered": None,
        "ok": "green",
        "missing": "red",
        "error": "red",
    }.get(check.status, "yellow")
    sign_off = {"none": None, "current": "green", "stale": "yellow"}
    letters = [
        ("H", "green" if check.hypothesis else None),
        ("A", answer),
        ("V", sign_off[check.verification_status]),
        ("V", sign_off[check.validation_status]),
    ]
    return " ".join(
        typer.style(letter, fg=color) if color else typer.style("-", dim=True)
        for letter, color in letters
    )


def format_status(status: QuestionsStatus, verbose: bool = False) -> str:
    """A human-readable report, one block per question needing attention.

    With ``verbose``, every answered question is listed with its evidence.
    """
    lines: list[str] = []
    answered = status.answered
    if not status.questions:
        return "No questions defined."
    for q in status.questions:
        # An unattributed entry is advisory rather than a failure, but it
        # is only ever said here, so it earns the question a block
        needs_attention = (
            q.status in ("missing", "error", "stale", "frozen")
            or "stale" in (q.verification_status, q.validation_status)
            or any(
                ev.status in ("unattributed", "changed") for ev in q.evidence
            )
        )
        if not verbose and not needs_attention:
            continue
        where = f"{q.project}: " if q.project else ""
        signed = "".join(
            f", {label} {state}"
            for label, state in [
                ("verification", q.verification_status),
                ("validation", q.validation_status),
            ]
            if state != "none"
        )
        lines.append(f"{where}{q.index}. [{q.status}{signed}] {q.question}")
        if q.message:
            lines.append(f"     {q.message}")
        if verbose and q.stages:
            lines.append(f"     stages: {' -> '.join(q.stages)}")
        for label, sign_offs in [
            ("verified", q.verifications),
            ("validated", q.validations),
        ]:
            for c in sign_offs:
                if not verbose and c.status != "stale":
                    continue
                when = f" on {c.date}" if c.date else ""
                detail = f" -- {c.message}" if c.message else ""
                lines.append(
                    f"     {label} by {c.by}{when} [{c.status}]{detail}"
                )
        for ev in q.evidence:
            if not verbose and ev.status in ("ok", "skipped"):
                continue
            where = f"{ev.path}" + (f":{ev.key}" if ev.key else "")
            where += f":{ev.lines}" if ev.lines else ""
            detail = f" -- {ev.message}" if ev.message else ""
            lines.append(
                f"     {ev.kind or 'file'} {where} [{ev.status}]{detail}"
            )
    if lines:
        lines.append("")
    n_ok = sum(1 for q in answered if q.status == "ok")
    lines.append(
        f"Questions answered: {len(answered)}/{len(status.questions)}"
    )
    if answered:
        lines.append(
            f"Answers backed by current evidence: {n_ok}/{len(answered)} "
            f"{calkit.check_or_x(n_ok == len(answered))}"
        )
        lines.append(
            f"Answers citing evidence that isn't there: "
            f"{len(status.missing)} {calkit.check_or_x(not status.missing)}"
        )
        lines.append(
            f"Answers with broken references: {len(status.errors)} "
            f"{calkit.check_or_x(not status.errors)}"
        )
        lines.append(
            f"Answers whose evidence the pipeline would rebuild: "
            f"{len(status.stale)} {calkit.check_or_x(not status.stale)}"
        )
        for label, what, n_signed, stale_qs in [
            (
                "verified",
                "approach or stages",
                sum(1 for q in answered if q.verifications),
                status.stale_verifications,
            ),
            (
                "validated",
                "question or evidence",
                sum(1 for q in answered if q.validations),
                status.stale_validations,
            ),
        ]:
            # No mark on the count: signing off is opt-in
            line = f"Answers {label}: {n_signed}/{len(answered)}"
            if n_signed:
                line += (
                    f", stale since their {what} changed: {len(stale_qs)} "
                    f"{calkit.check_or_x(not stale_qs)}"
                )
            lines.append(line)
    # No check mark either way on the rest: worth a look, not a verdict
    if status.frozen:
        lines.append(
            f"Answers resting on a frozen stage, unpinned: "
            f"{len(status.frozen)} (worth a look)"
        )
    no_evidence = sum(1 for q in answered if q.status == "no-evidence")
    if no_evidence:
        lines.append(
            f"Answers given without evidence: {no_evidence} (worth a look)"
        )
    if status.changed:
        lines.append(
            f"Evidence that changed after the answer was written: "
            f"{len(status.changed)} (worth a look)"
        )
    if status.unattributed:
        lines.append(
            "Evidence with nothing recorded behind it: "
            f"{len(status.unattributed)} (worth a look)"
        )
    if status.deprecated:
        lines.append(
            f"Evidence written as a 'result' with a key: "
            f"{len(status.deprecated)} (use 'kind: value')"
        )
    return "\n".join(lines)


def format_summary(status: QuestionsStatus) -> str:
    """One line on the state of the project's questions."""
    n_questions = len(status.questions)
    if not n_questions:
        return "No questions defined."
    parts = [f"{n_questions} question" + ("s" if n_questions != 1 else "")]
    counts = [
        (n_questions - len(status.answered), "unanswered"),
        (len(status.stale), "with stale evidence"),
        (len(status.missing), "with missing evidence"),
        (len(status.errors), "with broken references"),
        (len(status.frozen), "resting on a frozen stage"),
        (len(status.stale_verifications), "with a stale verification"),
        (len(status.stale_validations), "with a stale validation"),
        (
            sum(1 for q in status.answered if q.status == "no-evidence"),
            "with no evidence",
        ),
    ]
    parts += [f"{count} {label}" for count, label in counts if count]
    if len(parts) == 1:
        parts.append("all answered with current evidence ✅")
    return ", ".join(parts)

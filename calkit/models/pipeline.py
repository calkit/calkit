"""Pipeline models."""

from __future__ import annotations

import base64
import functools
import itertools
import json
import os
import posixpath
import re
import shlex
import urllib.parse
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    PrivateAttr,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema
from typing_extensions import Annotated

import calkit.google
import calkit.latex
from calkit.models.base import Model
from calkit.models.io import (
    PART_INPUTS,
    EnvVarInput,
    FilePartInput,
    FragmentInput,
    GoogleSlideOutput,
    InputsFromStageOutputs,
    ListFile,
    MarkdownIncludeInput,
    PathInput,
    PathOutput,
    PythonObjectInput,
    ScheduleInput,
    SlideOutput,
)
from calkit.models.iteration import (
    DateRangeIteration,
    ExpandedParametersType,
    ParameterIteration,
    ParametersType,
    RangeIteration,
    TableRow,
    fill_item_values,
    format_dates,
    get_date_range_state_dir,
)
from calkit.models.requirements import RequirementType

# Name for the environment of a Python script stage that names none, i.e.,
# the one its script declares in inline metadata
INLINE_ENVIRONMENT_NAME = "_inline"

# What a stage's 'inputs' can list
StageInput = (
    str
    | EnvVarInput
    | ScheduleInput
    | FilePartInput
    | PythonObjectInput
    | FragmentInput
    | SkipJsonSchema[MarkdownIncludeInput]
    | ListFile
    | PathInput
    | InputsFromStageOutputs
)
# Those that are parts of files
PartInput = (
    FilePartInput | PythonObjectInput | FragmentInput | MarkdownIncludeInput
)
# What a stage's 'outputs' can list
StageOutput = str | PathOutput | ListFile


def is_flag_and_value(arg: str) -> bool:
    """Whether a stage arg is a flag and its value in one item, e.g.,
    '--theta {theta}'.

    The shell splits these into separate arguments, as it always has, and
    existing projects rely on that, so they are left unquoted.
    """
    return (
        arg.startswith("-")
        and any(c.isspace() for c in arg)
        and '"' not in arg
        and "'" not in arg
    )


def quote_arg(arg: str) -> str:
    """A stage arg as one word of the shell command that runs it.

    Double quotes, since cmd.exe on Windows doesn't treat single quotes as
    quoting. An arg with no whitespace, with quotes of its own, or that is
    a flag and its value is left as it is, so commands compiled before
    stay the same.
    """
    if (
        not any(c.isspace() for c in arg)
        or '"' in arg
        or "'" in arg
        or is_flag_and_value(arg)
    ):
        return arg
    # Doubled, so a trailing backslash doesn't escape the closing quote
    body = arg.rstrip("\\")
    return '"' + body + "\\" * 2 * (len(arg) - len(body)) + '"'


def quote_literal_arg(arg: str) -> str:
    """An arg as one word that sh and cmd.exe, which DVC runs stage commands
    with on Windows, both pass through unchanged, so the command is the same
    on every platform.

    Double quotes protect everything else in both, so an arg with a
    character one of them still acts on there is refused rather than
    passed changed.
    """
    if arg and re.fullmatch(r"[\w@%+=:,./-]+", arg):
        return arg
    for char in ['"', "$", "`", "\n"]:
        if char in arg:
            raise ValueError(
                f"{arg!r} can't be passed to a shell unchanged on every "
                f"platform, since it contains {char!r}"
            )
    # Trailing backslashes are doubled, which both read back as one each
    body = arg.rstrip("\\")
    if "\\\\" in body:
        raise ValueError(
            f"{arg!r} can't be passed to a shell unchanged on every "
            "platform, since it contains consecutive backslashes"
        )
    return '"' + body + "\\" * 2 * (len(arg) - len(body)) + '"'


def quote_path_arg(path: str) -> str:
    """A path as one word, the same on every platform where it can be, as
    for :func:`quote_literal_arg`, otherwise quoted for sh alone, e.g., one
    with a '$' in it, which cmd.exe can't be given unchanged.
    """
    try:
        return quote_literal_arg(path)
    except ValueError:
        return shlex.quote(path)


def check_path_relative_and_child_of_cwd(s: str) -> str:
    # An empty or blank path is Path('.'), which passes every check below and
    # silently means the project root. Callers act on what they're given, so
    # for something like a map-paths destination that would target the whole
    # project rather than erroring.
    if not s.strip():
        raise ValueError("Path must not be empty")
    p = Path(s)
    # Enforce that the path is relative
    if p.is_absolute():
        raise ValueError(f"Path must be relative: {p}")
    # Enforce that the path is a child of the (resolved) CWD
    cwd = Path.cwd().resolve()
    # Resolve the path relative to the resolved CWD to get a full path for
    # comparison
    absolute_path = p.resolve(strict=False)
    # Check if the absolute path starts with the resolved CWD, ensuring it's a
    # child
    try:
        absolute_path.relative_to(cwd)
    except ValueError:
        raise ValueError(
            f"Path is not a child of the current working directory: {p}"
        )
    # Collapse any '..' lexically, so a path that walks back out and in again
    # can't reach a caller still spelled the original way. 'sub/..' passes the
    # containment check above, but left as-is it would be acted on verbatim.
    return posixpath.normpath(p.as_posix())


RelativeChildPathString = Annotated[
    str, AfterValidator(check_path_relative_and_child_of_cwd)
]


def compile_output_template(path: str) -> re.Pattern[str]:
    """Compile an iterated stage's output template, e.g., ``plot-{n}.png``,
    into a pattern matching what each iteration writes."""
    return re.compile(
        re.sub(r"(?:\\\$)?\\\{.*?\\\}", ".+", re.escape(path)) + r"\Z"
    )


def _non_glob_prefix(path: str) -> str:
    """Return the longest leading portion of a path containing no glob
    characters, so a pattern can be reduced to something usable as a DVC
    dependency, e.g. ``figures/*-umag.png`` becomes ``figures``.

    A path with no glob characters is returned unchanged.
    """
    kept = []
    for part in Path(path).as_posix().split("/"):
        if any(c in part for c in "*?["):
            break
        kept.append(part)
    return "/".join(kept)


def _remove_period_file(period_dir: str, stop: str) -> None:
    """Remove a date-range period's ``period.json``, if it has one, and the
    directories it leaves empty, up to ``stop``.
    """
    fpath = os.path.join(period_dir, "period.json")
    if not os.path.isfile(fpath):
        return
    os.remove(fpath)
    dpath = period_dir
    while os.path.normpath(dpath) != os.path.normpath(stop) and not (
        os.listdir(dpath)
    ):
        os.rmdir(dpath)
        dpath = os.path.dirname(dpath)


class StageIteration(Model):
    """A model for the ``iterate_over`` key in a stage definition.

    If ``arg_name`` is a list, ``values`` also must be a list of lists with
    each sublist the length of ``arg_name``, or, when it names two, date
    ranges, whose periods' windows give its start and end.

    Values can also be rows of a table, e.g., a site's name and location,
    each with the same keys. A stage refers to a row's first value as,
    e.g., ``{site}``, which also names its items, and to the others by
    key, e.g., ``{site.lat}``.
    """

    arg_name: str | list[str] = Field(
        description="Name(s) of the argument(s) to substitute into the "
        "stage's command and paths."
    )
    values: list[
        int
        | float
        | str
        | RangeIteration
        | DateRangeIteration
        | ParameterIteration
        | list[int | float | str]
        | TableRow
    ] = Field(description="Values over which to iterate.")
    exclude: list[int | float | str | dict[str, int | float | str]] | None = (
        Field(
            default=None,
            description="Items to leave out, each as the values an item "
            "has, by arg name, from this iteration or another of the "
            "stage's, e.g., {site: A, start: 2025-03-15}, or for a single "
            "'arg_name', just its value. An item with all of an exclusion's "
            "values is left out.",
        )
    )

    @field_validator("values", "exclude", mode="before")
    @classmethod
    def _format_dates(cls, value: Any) -> Any:
        return format_dates(value)

    @field_validator("values")
    @classmethod
    def validate_values_structure(cls, v, info):
        """Validate that values are structured correctly based on arg_name."""
        arg_name = info.data.get("arg_name")
        # If arg_name is a list, check that values contains lists of the
        # correct length
        if isinstance(arg_name, list):
            expected_length = len(arg_name)
            for i, value in enumerate(v):
                # A date range's windows have a start and an end
                if isinstance(value, DateRangeIteration):
                    if expected_length != 2:
                        raise ValueError(
                            "A date range needs two arg names, for its "
                            "windows' start and end"
                        )
                    if value.state_storage is not None:
                        raise ValueError(
                            "A date range keeping state needs a single "
                            "arg_name, for its periods"
                        )
                    continue
                # TODO: Support RangeIteration and ParameterIteration
                if isinstance(value, (RangeIteration, ParameterIteration)):
                    raise ValueError(
                        "Ranges and parameters are not allowed when "
                        "arg_name is a list"
                    )
                # Check if the value is a list and has the correct length
                if not isinstance(value, list):
                    raise ValueError(
                        f"When arg_name is a list, all values must be lists; "
                        f"Value at index {i} is {type(value).__name__}"
                    )
                if len(value) != expected_length:
                    raise ValueError(
                        f"When arg_name has {expected_length} elements, "
                        f"each value list must have {expected_length} "
                        f"elements;  Value at index {i} has {len(value)} "
                        "elements"
                    )
        return v

    @model_validator(mode="after")
    def _one_state_storage(self) -> StageIteration:
        # Every item depends on its period's directory, so all must have one
        storage = {
            v.state_storage if isinstance(v, DateRangeIteration) else None
            for v in self.values
        }
        if len(storage) > 1:
            raise ValueError(
                f"Values of '{self.arg_name}' must all be date ranges with "
                "the same state_storage, or none may have one"
            )
        # Each period is an item, so no two ranges can share one's name.
        # With two arg names, items are windows, named by their bounds
        # instead.
        ranges = [
            v
            for v in self.values
            if isinstance(v, DateRangeIteration)
            and not v.used_arg_names
            and not isinstance(self.arg_name, list)
        ]
        for n, date_range in enumerate(ranges):
            for other in ranges[n + 1 :]:
                if date_range.shares_period_names(other):
                    raise ValueError(
                        f"Date ranges of '{self.arg_name}' overlap, so "
                        "they'd share periods"
                    )
        if not isinstance(self.arg_name, list):
            return self
        for value in self.exclude or []:
            if not isinstance(value, dict):
                raise ValueError(
                    f"Exclusions from '{self.arg_name}' must be mappings of "
                    "arg names to values, since it names more than one"
                )
        return self

    @property
    def used_arg_names(self) -> set[str]:
        """The names of other args whose values its date ranges' bounds
        use.
        """
        return {
            name
            for v in self.values
            if isinstance(v, DateRangeIteration)
            for name in v.used_arg_names
        }

    @property
    def exclusions(self) -> list[dict[str, int | float | str]]:
        """Each item to leave out, as the values it has, by arg name."""
        return [
            value if isinstance(value, dict) else {str(self.arg_name): value}
            for value in self.exclude or []
        ]

    @property
    def state_storage(self) -> str | None:
        """Where the state of each date-range period is kept, if anywhere."""
        first = self.values[0] if self.values else None
        if isinstance(first, DateRangeIteration):
            return first.state_storage
        return None

    def write_date_range_state(
        self, stage_name: str, wdir: str | None = None
    ) -> str | None:
        """Write each period's ``period.json``, if it changed, and remove
        those of periods no longer iterated over, returning the directory
        the periods are in.

        Only ``period.json`` is removed, since whatever else is in a
        period's directory was written there by something else. A closed
        period's window can't change while the range doesn't, so one
        already checked on this machine isn't read again.
        """
        import datetime

        from calkit.core import ensure_local_dir, write_if_changed

        if self.state_storage is None:
            return None
        local_dir = ensure_local_dir(wdir=wdir)
        state_dir = get_date_range_state_dir(stage_name, self.state_storage)
        root = os.path.join(wdir or ".", state_dir)
        ranges = [v for v in self.values if isinstance(v, DateRangeIteration)]
        periods = {p["period"]: p for v in ranges for p in v.periods}
        # Closed periods ending by 'closed_before' were checked for ranges
        # written as 'ranges'
        check_fpath = os.path.join(
            local_dir, "date-range-checks", f"{stage_name}.json"
        )
        key = [v.model_dump(mode="json") for v in ranges]
        try:
            with open(check_fpath) as f:
                check = json.load(f)
        except (OSError, ValueError):
            check = {}
        checked_before = (
            check.get("closed_before", "")
            if check.get("ranges") == key
            else ""
        )
        closed_before = ""
        one_day = datetime.timedelta(days=1)
        for name, period in periods.items():
            fpath = os.path.join(root, name, "period.json")
            last_day = datetime.date.fromisoformat(period["end"]) - one_day
            closed = period["through"] == last_day.isoformat()
            if closed:
                closed_before = max(closed_before, period["end"])
            if (
                closed
                and period["end"] <= checked_before
                and os.path.isfile(fpath)
            ):
                continue
            write_if_changed(fpath, json.dumps(period, indent=2) + "\n")
        write_if_changed(
            check_fpath,
            json.dumps({"ranges": key, "closed_before": closed_before}) + "\n",
        )
        for name in os.listdir(root) if os.path.isdir(root) else []:
            if name not in periods:
                _remove_period_file(os.path.join(root, name), stop=root)
        return state_dir

    def expand_values(
        self,
        params: ParametersType | ExpandedParametersType,
        item: dict | None = None,
    ) -> list[int | float | str | dict[str, int | float | str]]:
        """The values, with ranges and parameters expanded, as mappings by
        arg name if there's more than one, and with ``item``, the values of
        an item's other args, filled into date ranges' bounds.
        """
        vals: list[int | float | str | dict[str, int | float | str]] = []
        if isinstance(self.arg_name, list):
            # Expand into a list of dictionaries, in which case the DVC arg
            # name must be auto-generated
            for vals_list in self.values:
                if isinstance(vals_list, DateRangeIteration):
                    date_range = (
                        vals_list.fill(item) if item is not None else vals_list
                    )
                    vals += [
                        dict(zip(self.arg_name, [p["start"], p["end"]]))
                        for p in date_range.periods
                    ]
                    continue
                if not isinstance(vals_list, list):
                    raise ValueError(
                        "Expected a list for vals_list, got "
                        f"{type(vals_list).__name__}"
                    )
                v = {}
                for n, name in enumerate(self.arg_name):
                    v[name] = vals_list[n]
                vals.append(v)
            return vals
        # arg_name is a string
        for vals_i in self.values:
            if isinstance(vals_i, ParameterIteration):
                vals += vals_i.values_from_params(params)
            elif isinstance(vals_i, DateRangeIteration):
                date_range = vals_i.fill(item) if item is not None else vals_i
                vals += date_range.values
            elif isinstance(vals_i, RangeIteration):
                vals += vals_i.values
            else:
                vals.append(vals_i)  # type: ignore[arg-type]
        # Rows are named by their first value, and filled in by key
        rows = [v for v in vals if isinstance(v, dict)]
        if rows and (
            len(rows) < len(vals)
            or any(
                list(row)[:1] != list(rows[0])[:1] or set(row) != set(rows[0])
                for row in rows
            )
        ):
            raise ValueError(
                f"Values of '{self.arg_name}' must all be rows with the same "
                "keys, starting with the same one, or none can be"
            )
        return vals


EnvDefaultsMode = Literal["ignore", "replace", "merge"]


class StageSchedulerOptions(Model):
    """Parameters for running a stage on a job scheduler (SLURM or PBS).

    The environment-level ``default_options`` are applied by ``calkit
    scheduler batch`` at submission time, in the mode ``env_default_options``
    names: ``replace`` (the default) uses them only when the stage names
    none of its own, ``merge`` puts them before the stage's, and ``ignore``
    never applies them.

    ``setup`` and ``env_default_setup`` were once written here too. They
    belong to the stage, not to the scheduler: a stage on a ``system``
    environment has setup commands and no scheduler at all. They are still
    accepted here and hoisted onto the stage when it loads.
    """

    options: list[str] | None = Field(
        default=None,
        description="Options passed to the scheduler at submission.",
    )
    setup: list[str] | None = Field(
        default=None,
        deprecated=True,
        description="Deprecated; set 'setup' on the stage itself. Setup "
        "commands are not a scheduler concept, and a stage on a 'system' "
        "environment needs them too.",
    )
    env_default_options: EnvDefaultsMode = Field(
        default="replace",
        description="How to combine 'options' with the environment's "
        "default_options.",
    )
    env_default_setup: EnvDefaultsMode = Field(
        default="replace",
        deprecated=True,
        description="Deprecated; set 'env_default_setup' on the stage "
        "itself, alongside its 'setup'.",
    )
    log_path: str | None = Field(
        default=None, description="Path at which to write the job log."
    )
    log_storage: Literal["git", "dvc"] | None = Field(
        default="git", description="Where to store the job log."
    )


def _allow_null(schema: dict[str, Any]) -> None:
    """Let a list field's published schema accept null as well as an array.

    An empty ``inputs:`` key parses as null, which ``Stage`` normalizes to an
    empty list. Without this the generated schema would reject a stage that
    loads and runs fine, which is the one thing the schema must never do.
    """
    annotations = {"title", "description", "default", "deprecated"}
    inner = {k: v for k, v in schema.items() if k not in annotations}
    for key in inner:
        schema.pop(key)
    schema["anyOf"] = [inner, {"type": "null"}]


def _allow_null_without_default(schema: dict[str, Any]) -> None:
    """Let a field's published schema accept null, without showing its
    default, which is an internal name.
    """
    _allow_null(schema)
    schema.pop("default", None)


def _unique_paths(paths: list[str]) -> list[str]:
    """Drop repeated paths, keeping the order they were first added in.

    A stage can name the same path more than once: a document's target is
    often also one of its inputs, and one source can be copied to several
    destinations. DVC warns about a duplicate dep on every run, so the
    generated stage lists each path once.
    """
    seen: set[str] = set()
    unique: list[str] = []
    for path in paths:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


class Stage(Model):
    """A stage in the pipeline."""

    name: str | None = Field(
        default=None,
        description="The stage's name, which must match its key if set.",
    )
    kind: Literal[
        "python-script",
        "latex",
        "quarto",
        "myst",
        "typst",
        "matlab-script",
        "matlab-command",
        "command",
        "docker-command",
        "shell-command",
        "shell-script",
        "jupyter-notebook",
        "r-script",
        "julia-script",
        "julia-command",
        "word-to-pdf",
        "manual-step",
        "inkscape-export",
        "gimp-export",
        "pptx-export",
        "mermaid-export",
        "google-slides-export",
        "google-drawings-export",
        "google-docs-export",
        "google-sheets-export",
        "map-paths",
        "marimo-html-wasm",
        "markdown",
        "markdown-includes",
        "markdown-pdf",
        "procedure",
        "questions-to-latex",
        "references-check",
    ] = Field(description="What kind of stage this is.")
    environment: str = Field(
        description="Name of the environment in which to run this stage."
    )
    # Constrained like other stage path fields (e.g. MatlabScriptStage's
    # matlab_path): this becomes the DVC stage's working directory and is
    # joined with the stage's other paths, where an absolute value would
    # silently win, so an unchecked one lets a project's pipeline run
    # against paths outside itself.
    wdir: RelativeChildPathString | None = Field(
        default=None,
        description="Working directory in which to run, relative to the "
        "project root. Note that all other paths in the stage are relative "
        "to this.",
    )
    # TODO: Support other input types
    inputs: list[StageInput] = Field(
        default=[],
        description="Paths this stage depends on, which trigger a rerun when "
        "they change. Normally plain path strings; an object carrying a "
        "'path' is also accepted, an 'env-var' entry makes the stage "
        "depend on an environment variable's value, a 'schedule' entry "
        "makes it run once per period, e.g., once a day, a 'file-part' "
        "entry makes it depend on part of a file, a 'python-object' entry "
        "on a function, class, or variable in a Python file, a 'fragment' "
        "entry on lines marked in a text file, and a 'list-file' entry names "
        "a file listing more of them.",
        json_schema_extra=_allow_null,
    )
    # TODO: Support database outputs
    outputs: list[StageOutput] = Field(
        default=[],
        description="Paths this stage produces. A 'list-file' entry names a "
        "file listing more of them.",
        json_schema_extra=_allow_null,
    )
    always_run: bool = Field(
        default=False,
        description="Run this stage every time the pipeline is run, even if "
        "nothing has changed.",
    )
    iterate_over: list[StageIteration] | None = Field(
        default=None,
        description="Arguments over which to run this stage multiple times.",
    )
    description: str | None = Field(
        default=None, description="A description of what this stage does."
    )
    frozen: bool = Field(
        default=False,
        description="Never rerun this stage, treating its outputs as "
        "up-to-date, unless it's named outright with 'calkit run --force'.",
    )
    scheduler: StageSchedulerOptions | None = Field(
        default=None,
        description="Options for running this stage on a job scheduler "
        "(SLURM or PBS).",
    )
    setup: list[str] | None = Field(
        default=None,
        description="Commands run before this stage's own command, in the "
        "same shell as the command, so a variable they set or a function "
        "they define is in scope for it, exported or not. Combined "
        "with the environment's 'default_setup' as 'env_default_setup' "
        "says. Only for environments that have one: 'system', 'slurm', "
        "and 'pbs'.",
    )
    env_default_setup: EnvDefaultsMode = Field(
        default="replace",
        description="How to combine 'setup' with the environment's "
        "'default_setup'. 'replace' (default) runs the environment's only "
        "when the stage names none of its own; 'merge' runs the "
        "environment's first, then the stage's; 'ignore' never runs the "
        "environment's.",
    )
    requirements: list[RequirementType] = Field(
        default=[],
        description="What must be true where this stage runs, in addition "
        "to its environments' requirements. On a machine where they aren't "
        "met, the stage is skipped and keeps its outputs.",
    )
    # Do not allow extra keys
    model_config = ConfigDict(extra="forbid")
    # Resolved at pipeline-compilation time by set_stage_scheduler_options;
    # all scheduler kinds now emit ``calkit scheduler batch``.
    _scheduler_cli_alias: str = PrivateAttr(default="scheduler")
    # The outer env's kind (``slurm`` or ``pbs``) when this stage runs
    # through a job scheduler; used to derive the default log path so the
    # log file can be tracked as a DVC output.
    _scheduler_kind: str | None = PrivateAttr(default=None)
    # The name of the outer ``system`` env when this stage runs on a
    # particular machine, whether or not it also names an inner runtime, so
    # the compiled command dispatches there first. Also resolved by
    # set_stage_scheduler_options.
    _system_env: str | None = PrivateAttr(default=None)
    # The setup commands this stage actually runs, with the environment's
    # 'default_setup' already merged in per 'env_default_setup'. Resolved
    # when the pipeline is compiled, so the command in dvc.yaml says
    # everything that runs and DVC reruns the stage when any of it changes.
    # For a machine switch, only the stage's own, since the pick's defaults
    # are merged where it runs.
    _system_env_setup: list[str] = PrivateAttr(default_factory=list)
    # Whether its system env leaves 'calkit xenv' nothing to do, with no
    # machine to reach, setup to run, or lock to check, so a command that
    # takes the env itself needn't be wrapped in it
    _system_env_passive: bool = PrivateAttr(default=False)
    # Env vars whose values this stage depends on, from its own inputs and
    # its environments', resolved when the pipeline is compiled
    _env_var_names: list[str] = PrivateAttr(default_factory=list)
    # The runtime environment each item of an iterated stage uses, when its
    # environment depends on their values, resolved when the pipeline is
    # compiled
    _item_environments: list[str] = PrivateAttr(default_factory=list)
    # The parts of files the stage reads, which it depends on rather than the
    # whole files, set when the pipeline is compiled; see calkit.file_parts
    _file_parts: list[str] = PrivateAttr(default_factory=list)
    # Declared so the published schema accepts what the validator below
    # already migrates; without it an editor flags a ``slurm:`` stage that
    # runs fine.
    slurm: StageSchedulerOptions | None = Field(
        default=None,
        deprecated=True,
        description="Deprecated name for 'scheduler'; set 'scheduler' instead.",
    )

    @field_validator("iterate_over")
    @classmethod
    def _one_date_range_state(
        cls, value: list[StageIteration] | None
    ) -> list[StageIteration] | None:
        # The periods of two would share the stage's state directory
        if len([it for it in value or [] if it.state_storage]) > 1:
            raise ValueError(
                "Only one iteration of a stage can have a state_storage"
            )
        return value

    @field_validator("iterate_over")
    @classmethod
    def _known_arg_names(
        cls, value: list[StageIteration] | None
    ) -> list[StageIteration] | None:
        arg_names = set()
        for it in value or []:
            names = (
                it.arg_name if isinstance(it.arg_name, list) else [it.arg_name]
            )
            arg_names |= set(names)
        for it in value or []:
            for exclusion in it.exclusions:
                unknown = set(exclusion) - arg_names
                if unknown:
                    raise ValueError(
                        f"Exclusion {exclusion} names {sorted(unknown)}, "
                        "which the stage doesn't iterate over"
                    )
        # A date range can use the values of iterations before its own
        earlier: set[str] = set()
        for it in value or []:
            unknown = it.used_arg_names - earlier
            if unknown:
                raise ValueError(
                    f"Date ranges of '{it.arg_name}' use {sorted(unknown)}, "
                    "which no iteration before them names"
                )
            names = (
                it.arg_name if isinstance(it.arg_name, list) else [it.arg_name]
            )
            earlier |= set(names)
        return value

    @model_validator(mode="before")
    @classmethod
    def normalize_legacy_keys(cls, data: Any) -> Any:
        """Accept older and looser spellings of a stage's keys.

        Migrates the old ``slurm:`` field to ``scheduler:``, and treats an
        empty ``inputs:``/``outputs:`` key, which parses as None, the same as
        omitting it rather than failing to load the stage.

        Works on a copy, so validating a stage doesn't rewrite the caller's
        parsed ``calkit.yaml`` underneath it.
        """
        if not isinstance(data, dict):
            return data
        if "slurm" in data and data.get("scheduler") is not None:
            raise ValueError(
                "Stage has both 'slurm' and 'scheduler' options set; "
                "remove 'slurm' (use 'scheduler' only)"
            )
        data = {
            k: v
            for k, v in data.items()
            if not (k in ("inputs", "outputs") and v is None)
        }
        if "slurm" in data:
            data["scheduler"] = data.pop("slurm")
        # 'setup' and 'env_default_setup' used to be written under the
        # scheduler block. They describe the stage, not the scheduler, so
        # they are hoisted here. A caller that built the options in Python
        # is handled the same way as parsed YAML: leaving those set on the
        # object would drop them silently, since nothing reads them there
        # any more. Either form is copied first, so the caller's own dict
        # or model isn't rewritten underneath it.
        scheduler = data.get("scheduler")
        if isinstance(scheduler, StageSchedulerOptions):
            scheduler = scheduler.model_dump(exclude_defaults=True)
        if isinstance(scheduler, dict):
            scheduler = dict(scheduler)
            hoisted = False
            for key in ("setup", "env_default_setup"):
                if scheduler.get(key) is None:
                    continue
                if data.get(key) is not None:
                    raise ValueError(
                        f"Stage sets '{key}' both on itself and under "
                        f"'scheduler'; keep the one on the stage"
                    )
                data[key] = scheduler.pop(key)
                hoisted = True
            # A block that held nothing but setup commands is now empty, and
            # writing 'scheduler: {}' back to calkit.yaml would leave the
            # reader wondering what was meant to be in it
            data["scheduler"] = scheduler if scheduler or not hoisted else None
        return data

    def to_ck_dict(self) -> dict:
        """Dump the stage for calkit.yaml, omitting fields left at their
        defaults so we don't write a bunch of nulls and empty lists.

        ``kind`` is kept even though subclasses define it with a default,
        since it's the discriminator needed to load the stage back.
        """
        return {"kind": self.kind} | self.model_dump(exclude_defaults=True)

    @property
    def outer_environment(self) -> str:
        """The outer environment of the stage, in case it is nested."""
        from calkit.environments import COMPOSITE_ENV_SEP

        if self.environment.count(COMPOSITE_ENV_SEP) == 1:
            return self.environment.split(COMPOSITE_ENV_SEP)[0]
        elif self.environment.count(COMPOSITE_ENV_SEP) > 1:
            raise ValueError(
                f"Invalid environment name '{self.environment}': more than one "
                f"composite environment separator '{COMPOSITE_ENV_SEP}'"
            )
        return self.environment

    @property
    def inner_environment(self) -> str:
        """The inner environment of the stage, in case it is nested."""
        from calkit.environments import COMPOSITE_ENV_SEP

        if self.environment.count(COMPOSITE_ENV_SEP) == 1:
            return self.environment.split(COMPOSITE_ENV_SEP)[1]
        elif self.environment.count(COMPOSITE_ENV_SEP) > 1:
            raise ValueError(
                f"Invalid environment name '{self.environment}': more than one "
                f"composite environment separator '{COMPOSITE_ENV_SEP}'"
            )
        return self.environment

    @property
    def environment_names(self) -> list[str]:
        """The environments this stage uses, inner first, with its items'."""
        names = [self.inner_environment, self.outer_environment]
        names += self._item_environments
        return [n for n in dict.fromkeys(names) if "{" not in n]

    @property
    def dvc_cmd(self) -> str:
        raise NotImplementedError

    def path_from_wdir(self, path: str) -> str:
        """A project-relative path as seen from the stage's ``wdir``.

        DVC resolves a stage's command and deps from its ``wdir``, but the
        files Calkit generates for it live under the project root.
        """
        if self.wdir is None:
            return path
        return posixpath.relpath(path, posixpath.normpath(self.wdir))

    def get_project_path(self, path: str) -> str:
        """A path relative to the stage's ``wdir``, relative to the
        project.
        """
        return posixpath.normpath(posixpath.join(self.wdir or "", path))

    @property
    def source_document_path(self) -> str | None:
        """The document it builds, relative to the project, e.g., a LaTeX
        stage's source, if it builds one.
        """
        return None

    @property
    def built_document_path(self) -> str | None:
        """The one file it builds its document into, relative to the
        project, e.g., a LaTeX stage's PDF, which declares the document,
        if it builds one.
        """
        return None

    @property
    def file_stem(self) -> str:
        """The stage's name as a file name, unique among stages."""
        import hashlib

        name = self.name or ""
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
        if safe != name:
            # So, e.g., 'a b' and 'a_b' don't share a file
            safe += "-" + hashlib.md5(name.encode()).hexdigest()[:8]
        return safe

    @property
    def setup_file_path(self) -> str | None:
        """Where this stage's resolved setup commands are written.

        The compiled command names this path rather than carrying the
        commands themselves. DVC runs a stage's command through cmd.exe on
        Windows and through ``$SHELL`` elsewhere, and no one quoting
        survives both: single quotes are literal to cmd.exe, and double
        quotes let a POSIX shell expand ``$(...)`` at the wrong time. A
        path has no spaces or metacharacters, so it survives either.

        It is a DVC dep, so editing either list reruns the stage. It is
        not committed: unlike an import's lock file, nothing here is
        unrecoverable -- it is derived from ``calkit.yaml`` and rewritten
        by every compile, which is to say by every ``calkit run`` and
        ``calkit status``, the same way a cleaned notebook is.
        """
        if not self._system_env_setup:
            return None
        return posixpath.join(
            ".calkit", "stage-setup", f"{self.file_stem}.json"
        )

    def write_setup_file(self, wdir: str | None = None) -> str | None:
        """Write the resolved setup commands, returning the path."""
        import json

        rel_path = self.setup_file_path
        if rel_path is None:
            return None
        from calkit.core import write_if_changed

        fpath = os.path.join(wdir, rel_path) if wdir else rel_path
        # Byte-identical on every platform, since it's a DVC dep, so the
        # stage would otherwise rerun purely from switching machine
        write_if_changed(
            fpath, json.dumps(self._system_env_setup, indent=2) + "\n"
        )
        return rel_path

    def get_file_parts(
        self, ck_info: dict, project_dir: str | None = None
    ) -> list[str]:
        """The parts of files the stage reads, as their paths, which it
        depends on rather than the whole files, so it goes out of date when
        what it reads changes and not when, e.g., the project's description
        does. None for most kinds."""
        return []

    @property
    def part_inputs(self) -> list[PartInput]:
        """The parts of files among its inputs, including any found when it's
        preprocessed."""
        return [i for i in self.inputs if isinstance(i, PART_INPUTS)]

    def get_input_parts(
        self, is_output: Callable[[str], bool], items: list[dict]
    ) -> dict[str, list[str]]:
        """The dependencies for the parts of files among the stage's inputs,
        relative to the project, each with the parts to write for it, i.e.,
        one for each of an iterated stage's ``items``, its values filled in.

        One depends on the whole file, with none to write, if a stage makes
        it, if an item's value is written differently in a part's path, or if
        its path would be longer than file systems allow.
        """
        import calkit.file_parts as file_parts

        deps: dict[str, list[str]] = {}
        for i in self.part_inputs:
            source = posixpath.normpath(
                posixpath.join(self.wdir or "", i.path)
            )
            for key in i.keys:
                section = file_parts.get_input_section(source, key)
                dep = file_parts.get_path(source, section)
                for name in re.findall(r"\{[\w.]+\}", source + key):
                    dep = dep.replace(urllib.parse.quote(name, safe=""), name)
                parts: list[str] = []
                for values in items:
                    item_source = fill_item_values(source, values)
                    part = file_parts.get_path(
                        item_source, fill_item_values(section, values)
                    )
                    # It, or a folder it's in
                    paths = itertools.accumulate(
                        item_source.split("/"), posixpath.join
                    )
                    if (
                        part != fill_item_values(dep, values)
                        or any(
                            len(name) > file_parts.MAX_NAME_LENGTH
                            for name in part.split("/")
                        )
                        or any(is_output(p) for p in paths)
                    ):
                        dep, parts = source, []
                        break
                    parts.append(part)
                deps[dep] = parts
        return deps

    @property
    def env_var_file_path(self) -> str | None:
        """Where hashes of the env vars this stage depends on are written.

        Rewritten by every compile from this machine's values, and not
        committed, like the setup file: ``dvc.lock`` records its checksum.
        """
        if not self._env_var_names:
            return None
        return posixpath.join(".calkit", "env-vars", f"{self.file_stem}.json")

    def write_env_var_file(
        self,
        values: dict[str, str | None],
        wdir: str | None = None,
        keep_unset: bool = False,
    ) -> str | None:
        """Write hashes of the env vars this stage depends on.

        With ``keep_unset``, one with no value here keeps the hash already
        recorded.
        """
        import hashlib
        import json

        rel_path = self.env_var_file_path
        if rel_path is None:
            return None
        fpath = os.path.join(wdir, rel_path) if wdir else rel_path
        try:
            with open(fpath) as f:
                existing = f.read()
            recorded = json.loads(existing)
        except (OSError, ValueError):
            existing, recorded = None, {}
        hashes = {
            name: (
                (recorded.get(name) if keep_unset else None)
                if values.get(name) is None
                else hashlib.sha256(str(values[name]).encode()).hexdigest()
            )
            for name in self._env_var_names
        }
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        content = json.dumps(hashes, indent=2, sort_keys=True) + "\n"
        if existing == content:
            return rel_path
        with open(fpath, "w", newline="\n") as f:
            f.write(content)
        return rel_path

    @property
    def input_paths(self) -> list[str]:
        """The paths among this stage's inputs, i.e., not what's generated
        for it, e.g., its schedule's period file.
        """
        paths = []
        for i in self.inputs:
            # What a list file lists, and the file or the part of it the
            # stage depends on, are filled in as paths before compiling
            if isinstance(
                i,
                (
                    InputsFromStageOutputs,
                    EnvVarInput,
                    ScheduleInput,
                    ListFile,
                    *PART_INPUTS,
                ),
            ):
                continue
            path = i if isinstance(i, str) else i.path
            if path not in paths:
                paths.append(path)
        return paths

    def preprocess(
        self,
        project_dir: str | None,
        is_output: Callable[[str], bool],
        write_files: bool = False,
        is_exact_output: Callable[[str], bool] | None = None,
    ) -> None:
        """Work out what the stage depends on from the project before it's
        compiled, for a kind of stage whose sources name some of it.

        ``project_dir`` is where the project is, and ``is_output`` says
        whether a stage makes a project path, including by matching an
        iterated stage's output pattern, while ``is_exact_output`` says
        whether a stage declares it as is. With ``write_files``, the stage also
        writes files it reads that aren't kept in the project, since it's
        about to run or have its status checked. That happens on every
        call, so only fast work belongs here.
        """

    @property
    def dvc_deps(self) -> list[str]:
        deps = []
        setup_file = self.setup_file_path
        if setup_file is not None:
            deps.append(self.path_from_wdir(setup_file))
        env_var_file = self.env_var_file_path
        if env_var_file is not None:
            deps.append(self.path_from_wdir(env_var_file))
        for part in self._file_parts:
            deps.append(self.path_from_wdir(part))
        for i in self.inputs:
            if isinstance(i, ScheduleInput):
                period_file = self.path_from_wdir(i.period_file_path)
                if period_file not in deps:
                    deps.append(period_file)
        # Each item's period directory, filled in when the matrix is formatted
        for it in self.iterate_over or []:
            if it.state_storage is not None and isinstance(it.arg_name, str):
                state_dir = get_date_range_state_dir(
                    str(self.name), it.state_storage
                )
                deps.append(
                    self.path_from_wdir(f"{state_dir}/{{{it.arg_name}}}")
                )
        for path in self.input_paths:
            if path not in deps:
                deps.append(path)
        return deps

    @property
    def dvc_outs(self) -> list[str | dict]:
        outs = []
        for out in self.outputs:
            if isinstance(out, str):
                outs.append(out)
            elif isinstance(out, PathOutput):
                outs.append(
                    {
                        out.path: dict(
                            cache=out.storage == "dvc",
                            persist=not out.delete_before_run,
                        )
                    }
                )
        return outs

    @property
    def xenv_cmd(self) -> str:
        """Return the command prefix for running in an environment, if
        needed.

        When a stage uses a job-scheduler env (SLURM or PBS), the prefix
        is a ``calkit scheduler batch`` invocation. If the scheduler env
        wraps a separate inner env (composite syntax
        ``<scheduler-env>:<inner-env>``), we additionally wrap the
        scheduled command with ``calkit xenv -n <inner-env>``. For a plain
        scheduler env (no inner runtime needed), we skip the inner xenv
        wrap and let the user's command run directly inside the job.

        A ``system`` env says which machine to run on rather than what to
        run in, so it wraps the same way: ``<system-env>:<inner-env>``
        dispatches to the machine and activates the runtime once there.
        """
        if self.environment == "_system" and self.scheduler is None:
            return ""
        if self.scheduler is not None:
            sched_cmd = self.scheduler_cmd
            if self.inner_environment == self.outer_environment:
                # Plain scheduler env: no inner runtime to dispatch into.
                return sched_cmd + " --command --"
            return sched_cmd + " --command -- " + self.inner_cmd
        if self._system_env is not None:
            # Dispatch to the machine, telling it what this stage reads and
            # writes so the transfer follows the pipeline instead of a
            # hand-maintained list that can drift out of step with it.
            # Nothing about what to move: the transfer works that out
            # from the snapshot and from what the workspace says the run
            # produced, so it can't fall out of step with the pipeline
            cmd = f"calkit xenv -n {self._system_env} --no-check"
            # The whole chain, the environment's defaults included, is
            # already merged and written beside the pipeline; the command
            # names the file rather than carrying the commands, since no
            # shell quoting survives both cmd.exe and a POSIX shell. The
            # file is a dep, so editing either list still reruns the stage.
            setup_file = self.setup_file_path
            if setup_file is not None:
                cmd += f" --setup-file {self.path_from_wdir(setup_file)}"
            if self.inner_environment == self.outer_environment:
                return cmd + " --"
            # The inner xenv runs in the workspace rather than here
            return cmd + " -- " + self.inner_cmd
        return self.inner_cmd

    @property
    def inner_cmd(self) -> str:
        """Return the command that runs this stage's command in its inner
        environment, which ``xenv_cmd`` ends with.
        """
        return f"calkit xenv -n {self.inner_environment} --no-check --"

    @property
    def runs_in_shell(self) -> bool:
        """Whether the command reaches a shell with no runtime in between.

        True for ``_system``, for a system or scheduler environment used on
        its own, i.e., wrapping no inner environment, since then the stage's
        command runs as it is on that machine. Stages whose command is code
        for an interpreter, e.g., MATLAB, have to start it themselves then.
        """
        if self.environment == "_system":
            return True
        if self._system_env is not None or self.scheduler is not None:
            return self.inner_environment == self.outer_environment
        return False

    @property
    def dvc_out_paths(self) -> list[str]:
        """The paths this stage writes, however its outputs are spelled."""
        paths = []
        for out in self.dvc_outs:
            path = out if isinstance(out, str) else next(iter(out))
            if path not in paths:
                paths.append(path)
        return paths

    @property
    def scheduler_cmd(self) -> str:
        """Build the ``calkit scheduler batch`` invocation for this stage."""
        if self.scheduler is None:
            raise ValueError("Stage has no scheduler options")
        opts = self.scheduler
        cmd = f"calkit {self._scheduler_cli_alias} batch --name {self.name}"
        if self.iterate_over is not None:
            arg_names = []
            for item in self.iterate_over:
                if isinstance(item.arg_name, list):
                    arg_names += item.arg_name
                else:
                    arg_names.append(item.arg_name)
            cmd += "@" + ",".join(
                [f"{{{arg_name}}}" for arg_name in arg_names]
            )
        # Only emit the flag when the stage overrides the default mode
        # (``replace``); this keeps the compiled cmd minimal.
        if opts.env_default_options != "replace":
            cmd += f" --env-default-options {opts.env_default_options}"
        if self.env_default_setup != "replace":
            cmd += f" --env-default-setup {self.env_default_setup}"
        if self.environment != "_system":
            cmd += f" --environment {self.outer_environment}"
        if opts.log_path is not None:
            cmd += f" --log-path {shlex.quote(opts.log_path)}"
        for dep in self.dvc_deps:
            cmd += f" --dep {dep}"
        for out in self.outputs:
            if isinstance(out, str):
                cmd += f" --out {out}"
            elif isinstance(out, PathOutput) and out.delete_before_run:
                cmd += f" --out {out.path}"
        # Check for any missing outs in dvc_outs (e.g., implicit notebook
        # stage outputs).
        for dvc_out in self.dvc_outs:
            if isinstance(dvc_out, str):
                txt = f" --out {dvc_out}"
                if txt not in cmd:
                    cmd += txt
            elif isinstance(dvc_out, dict):
                out_path = list(dvc_out.keys())[0]
                if not dvc_out[out_path].get("persist", False):
                    txt = f" --out {out_path}"
                    if txt not in cmd:
                        cmd += txt
        if opts.options is not None:
            for opt in opts.options:
                cmd += f" --option {opt}"
        setup_file = self.setup_file_path
        if setup_file is not None:
            cmd += f" --setup-file {self.path_from_wdir(setup_file)}"
        else:
            for setup_cmd in self.setup or []:
                cmd += f" --setup {shlex.quote(setup_cmd)}"
        return cmd

    @property
    def scheduler_log_output(self) -> PathOutput | None:
        """The log file produced by a scheduler-batched stage.

        Mirrors the default ``calkit scheduler batch`` chooses at runtime
        (``.calkit/scheduler/logs/<name>.out``) unless the stage explicitly
        sets ``scheduler.log_path``. For iterated stages, iteration arg
        names are interpolated as ``{arg}`` placeholders so the DVC
        matrix-format pass substitutes them into the per-item path.
        """
        if self.scheduler is None or self._scheduler_kind is None:
            return None
        log_path = self.scheduler.log_path
        if log_path is None:
            # Mirror what ``calkit scheduler batch`` chooses at runtime: the
            # CLI joins ``scheduler/logs/<--name>.out`` directly, and the
            # job name passed via ``scheduler_cmd`` already includes any
            # ``@{arg}`` suffix for iterated stages.
            log_path = f".calkit/scheduler/logs/{self.name}"
            if self.iterate_over is not None:
                arg_names = []
                for item in self.iterate_over:
                    if isinstance(item.arg_name, list):
                        arg_names += item.arg_name
                    else:
                        arg_names.append(item.arg_name)
                log_path += "@" + ",".join(
                    f"{{{arg_name}}}" for arg_name in arg_names
                )
            log_path += ".out"
        return PathOutput(
            path=log_path,
            storage=self.scheduler.log_storage,
            delete_before_run=False,
        )

    def get_app_versions(self) -> dict[str, str | None]:
        """The versions of apps it runs that it doesn't declare as
        requirements, by name, e.g., the one exporting a figure, to record
        with a run, or None for one that can't be read.
        """
        return {}

    def to_dvc(self) -> dict:
        """Convert to a DVC stage.

        Note that this does not handle ``from_stage_outputs`` input types,
        since that requires the entire pipeline.
        """
        cmd = self.dvc_cmd
        deps = self.dvc_deps
        for path in self.input_paths:
            if path not in deps:
                deps.append(path)
        # Each path appears once: a stage that names the same one twice, e.g.
        # a target that is also an input, otherwise reaches DVC as a duplicate
        deps = _unique_paths(deps)
        outs = self.dvc_outs
        log_out = self.scheduler_log_output
        if log_out is not None:
            log_entry = {
                log_out.path: {
                    "cache": log_out.storage == "dvc",
                    "persist": True,
                }
            }
            if not any(
                isinstance(o, dict) and log_out.path in o for o in outs
            ):
                outs.append(log_entry)
        # Scheduler-batched stages must persist their outputs: `calkit
        # scheduler batch` deletes and recreates them itself, and persisting
        # stops DVC from removing them before a re-run. That lets a job that
        # finished while the run was disconnected be recognized as done on the
        # next `calkit run` instead of being resubmitted.
        if self.scheduler is not None:
            persisted_outs: list[str | dict] = []
            for out in outs:
                if isinstance(out, str):
                    persisted_outs.append({out: {"persist": True}})
                else:
                    out_path = list(out.keys())[0]
                    out_opts = dict(out[out_path])
                    out_opts["persist"] = True
                    persisted_outs.append({out_path: out_opts})
            outs = persisted_outs
        stage = {"cmd": cmd, "deps": deps, "outs": outs}
        if self.wdir is not None:
            stage["wdir"] = self.wdir
        if self.always_run:
            stage["always_changed"] = True
        if self.frozen:
            stage["frozen"] = True
        return stage

    def extra_dvc_stages(
        self,
        revision_key: Callable[[str], str] | None = None,
        extra_inputs: list[str] | None = None,
    ) -> dict[str, dict]:
        """Additional DVC stages this one compiles into, keyed by name.

        Most stages are one for one. A stage produces more than one when
        the work has genuinely different inputs, so that a change to one
        part doesn't force the rest to run again.

        ``revision_key`` names a Git revision by the content of what the
        stage reads, for stages whose inputs are revisions rather than
        files. ``extra_inputs`` are paths the stage reads that are only
        known once the whole pipeline is compiled, e.g., other stages'
        outputs.
        """
        return {}


class PythonScriptStage(Stage):
    kind: Literal["python-script"] = "python-script"
    script_path: RelativeChildPathString = Field(
        description="Path to the Python script to run."
    )
    detect_inputs: bool | list[str] = Field(
        default=False,
        description="Detect the files the script reads, e.g., local modules it imports, "
        "before it runs, so they needn't be listed "
        "in 'inputs'. A list of files detects from them instead. Detection "
        "reruns when the script or what it last detected changes.",
    )
    args: list[str] = Field(
        default=[],
        description="Arguments passed to the script, each item one argument.",
    )
    environment: str = Field(
        default=INLINE_ENVIRONMENT_NAME,
        description=(
            "Name of the environment in which to run this stage. Omit it to "
            "run the script with uv in the environment its '# /// script' "
            "block declares (PEP 723), locked in a '.lock' file beside it."
        ),
        json_schema_extra=_allow_null_without_default,
    )

    # The .python-version uv reads for a script's own environment, as seen
    # from the stage's wdir, found when it's preprocessed
    _python_version_path: str | None = PrivateAttr(default=None)

    @field_validator("environment", mode="before")
    @classmethod
    def default_null_environment(cls, value: Any) -> Any:
        return INLINE_ENVIRONMENT_NAME if value is None else value

    @property
    def uses_inline_environment(self) -> bool:
        return self.environment == INLINE_ENVIRONMENT_NAME

    @property
    def dvc_cmd(self) -> str:
        if self.uses_inline_environment:
            cmd = f"uv run --locked --script {self.script_path}"
        else:
            cmd = f"{self.xenv_cmd} python {self.script_path}"
        for arg in self.args:
            cmd += f" {quote_arg(arg)}"
        return cmd.strip()

    @property
    def dvc_deps(self) -> list[str]:
        deps = [self.script_path]
        if self.uses_inline_environment:
            from calkit.environments.inline import get_lock_path

            deps.append(get_lock_path(self.script_path))
            if self._python_version_path is not None:
                deps.append(self.path_from_wdir(self._python_version_path))
        return deps + super().dvc_deps

    def preprocess(
        self,
        project_dir: str | None,
        is_output: Callable[[str], bool],
        write_files: bool = False,
        is_exact_output: Callable[[str], bool] | None = None,
    ) -> None:
        """Find the ``.python-version`` uv picks the interpreter for a
        script's own environment with, checking another stage doesn't make
        the script, since then there'd be no lock for it until that ran.
        """
        from calkit.environments.inline import get_python_version_path

        if not self.uses_inline_environment:
            return
        script_path = posixpath.normpath(
            posixpath.join(self.wdir or "", self.script_path)
        )
        if is_output(script_path):
            raise ValueError(
                f"Stage '{self.name}' runs {script_path}, which another "
                "stage makes, so it can't use the environment the script "
                "declares; set the stage's environment"
            )
        self._python_version_path = get_python_version_path(
            script_path, project_dir=project_dir or ""
        )


class MapPathsStage(Stage):
    class CopyFileToFile(Model):
        """Copy a single file to a single destination path."""

        kind: Literal["file-to-file"] = Field(
            default="file-to-file",
            description="Copy one file to one destination path.",
        )
        src: RelativeChildPathString = Field(
            description="Path to the file to copy."
        )
        dest: RelativeChildPathString = Field(
            description="Path to which the file is copied."
        )

        @property
        def arg(self) -> str:
            # Double quotes, since cmd.exe on Windows doesn't treat single
            # quotes as quoting and would let '>' trigger redirection.
            return f'--{self.kind} "{self.src}->{self.dest}"'

        @property
        def out_path(self) -> str:
            return self.dest

    class CopyFileToDir(Model):
        """Copy a single file into a directory, keeping its name."""

        kind: Literal["file-to-dir"] = Field(
            default="file-to-dir",
            description="Copy one file into a destination directory.",
        )
        src: RelativeChildPathString = Field(
            description="Path to the file to copy."
        )
        dest: RelativeChildPathString = Field(
            description="Path to the directory into which the file is copied."
        )

        @property
        def arg(self) -> str:
            # Double quotes, since cmd.exe on Windows doesn't treat single
            # quotes as quoting and would let '>' trigger redirection.
            return f'--{self.kind} "{self.src}->{self.dest}"'

        @property
        def out_path(self) -> str:
            return Path(self.dest, Path(self.src).name).as_posix()

    class DirToDirMerge(Model):
        """Copy a directory's contents into another, keeping what's there."""

        kind: Literal["dir-to-dir-merge"] = Field(
            default="dir-to-dir-merge",
            description="Merge one directory's contents into another.",
        )
        src: RelativeChildPathString = Field(
            description="Path to the directory to copy from."
        )
        dest: RelativeChildPathString = Field(
            description="Path to the directory to copy into."
        )

        @property
        def arg(self) -> str:
            # Double quotes, since cmd.exe on Windows doesn't treat single
            # quotes as quoting and would let '>' trigger redirection.
            return f'--{self.kind} "{self.src}->{self.dest}"'

        @property
        def out_path(self) -> str:
            return self.dest

    class DirToDirReplace(Model):
        """Replace a directory with the contents of another."""

        kind: Literal["dir-to-dir-replace"] = Field(
            default="dir-to-dir-replace",
            description="Replace the destination directory entirely.",
        )
        src: RelativeChildPathString = Field(
            description="Path to the directory to copy from."
        )
        dest: RelativeChildPathString = Field(
            description="Path to the directory to replace, which is deleted "
            "first."
        )

        @field_validator("dest")
        @classmethod
        def check_dest_is_not_project_root(cls, v: str) -> str:
            """Refuse to replace the project itself.

            This kind deletes its destination before copying, so a dest of
            '.' (which '' and 'sub/..' also reduce to) would remove the whole
            project. The other kinds only copy into their destination, so the
            project root is a fine target for them.
            """
            if v == ".":
                raise ValueError(
                    "Destination must not be the project root, since "
                    "dir-to-dir-replace deletes it before copying"
                )
            return v

        @property
        def arg(self) -> str:
            # Double quotes, since cmd.exe on Windows doesn't treat single
            # quotes as quoting and would let '>' trigger redirection.
            return f'--{self.kind} "{self.src}->{self.dest}"'

        @property
        def out_path(self) -> str:
            return self.dest

    kind: Literal["map-paths"] = "map-paths"
    environment: str = "_system"
    paths: list[MapPathsMapping] = Field(
        description="Copy operations to perform."
    )

    @classmethod
    def mapping_from(
        cls,
        src: str,
        dest: str,
        kind: MapPathsKind | None = None,
        is_dir: bool | None = None,
    ) -> MapPathsMapping:
        """Build one copy operation, working out its kind when not given.

        A directory is merged into its destination; a file is copied into
        a directory when ``dest`` ends with a slash and to a path otherwise.
        ``is_dir`` says what ``src`` is when the caller knows better than
        the filesystem (e.g., a DVC-tracked directory that isn't checked
        out); when it's None, ``src`` is looked up on disk. A ``kind`` that
        doesn't match what ``src`` is raises a ``ValueError``, since the
        copy would fail at run time.
        """
        if is_dir is None:
            is_dir = os.path.isdir(src)
        if kind is None:
            kind = (
                "dir-to-dir-merge"
                if is_dir
                else ("file-to-dir" if dest.endswith("/") else "file-to-file")
            )
        if is_dir != kind.startswith("dir"):
            what = "a directory" if is_dir else "a file"
            raise ValueError(f"'{src}' is {what}, so it can't be {kind}")
        return TypeAdapter(MapPathsMapping).validate_python(
            {"kind": kind, "src": src, "dest": dest.rstrip("/") or dest}
        )

    @property
    def dvc_cmd(self) -> str:
        cmd = "calkit map-paths"
        for path in self.paths:
            cmd += f" {path.arg}"
        return cmd

    @property
    def dvc_deps(self) -> list[str]:
        deps = []
        for path in self.paths:
            deps.append(path.src)
        return _unique_paths(deps + super().dvc_deps)

    @property
    def dvc_outs(self) -> list[dict]:
        """All DVC outs should not be cached, since they are just copies."""
        outs = []
        for path in self.paths:
            outs.append({path.out_path: {"cache": False, "persist": True}})
        return outs + super().dvc_outs


MapPathsKind = Literal[
    "file-to-file", "file-to-dir", "dir-to-dir-merge", "dir-to-dir-replace"
]
MapPathsMapping = Annotated[
    (
        MapPathsStage.CopyFileToFile
        | MapPathsStage.CopyFileToDir
        | MapPathsStage.DirToDirMerge
        | MapPathsStage.DirToDirReplace
    ),
    Discriminator("kind"),
]
# ``paths`` names the union above, which the nested classes it's made of
# can't precede, so the model finishes building here
MapPathsStage.model_rebuild()


class LatexStage(Stage):
    class PythonScriptDiffFilter(Model):
        """A Python script each marked-up document is piped through."""

        kind: Literal["python-script"] = Field(
            description="Run a Python script, reading the marked-up "
            "document on stdin and writing the result to stdout."
        )
        script_path: RelativeChildPathString = Field(
            description="Path to the Python script to run."
        )
        environment: str | None = Field(
            default=None,
            description="Environment to run the script in. Defaults to "
            "Calkit's own Python, which has only the standard library and "
            "Calkit's dependencies.",
        )
        args: list[str] = Field(
            default=[],
            description="Arguments passed to the script, each item one argument.",
        )

    kind: Literal["latex"] = "latex"
    target_path: str = Field(description="Path to the .tex file to compile.")
    output_dir: str | None = Field(
        default=None,
        description="Directory for latexmk output. Defaults to compiling in "
        "place, alongside the target.",
    )
    aux_dir: str | None = Field(
        default=None,
        description="Directory for latexmk auxiliary files.",
    )
    latexmkrc_path: str | None = Field(
        default=None, description="Path to a latexmkrc file to use."
    )
    pdf_storage: Literal["git", "dvc"] | None = Field(
        default="dvc", description="Where to store the resulting PDF."
    )
    diffs: list[str | list[str]] = Field(
        default=[],
        description="Comparisons to keep for this document, each a pair of "
        "revisions. A bare string compares that revision against the "
        "working tree, like the document itself is built from.",
    )
    diff_pdf_storage: Literal["git", "dvc"] | None = Field(
        default="dvc", description="Where to store the resulting diff PDFs."
    )
    keep_diff_tex: bool = Field(
        default=False,
        description="Keep the old, new, and marked-up .tex files beside "
        "each diff PDF for inspection.",
    )
    verbose: bool = Field(
        default=False, description="Show full latexmk output."
    )
    force: bool = Field(
        default=False,
        description="Keep compiling despite errors (latexmk -f).",
    )
    synctex: bool = Field(
        default=True,
        description="Generate SyncTeX data for editor/PDF navigation.",
    )
    latexmk_args: list[str] = Field(
        default=[],
        description="Extra arguments passed straight through to latexmk, for "
        "control Calkit does not model.",
    )
    latexdiff_args: list[str] = Field(
        default=[],
        description="Extra arguments passed straight through to latexdiff "
        "when building diffs, e.g., '--type=CFONT'. Changed figures are "
        "shown old and new unless '--graphics-markup' is set here.",
    )
    diff_filter: PythonScriptDiffFilter | None = Field(
        default=None,
        description="Script each marked-up document is piped through before "
        "it's built, e.g., to drop changes that don't change the rendered "
        "text.",
    )

    @property
    def source_document_path(self) -> str | None:
        return self.get_project_path(self.target_path)

    @property
    def built_document_path(self) -> str | None:
        return self.get_project_path(self.pdf_path)

    @property
    def diff_pairs(self) -> list[tuple[str, str]]:
        """The revisions to compare, oldest side first."""
        return calkit.latex.get_diff_pairs(self.diffs)

    @property
    def diff_paths(self) -> list[str]:
        return [
            calkit.latex.get_diff_path(self.target_path, from_ref, to_ref)
            for from_ref, to_ref in self.diff_pairs
        ]

    def extra_dvc_stages(
        self,
        revision_key: Callable[[str], str] | None = None,
        extra_inputs: list[str] | None = None,
    ) -> dict[str, dict]:
        """One stage per diff, separate from building the document.

        A diff has different inputs from the document it describes, and
        some of those inputs aren't files at all, so folding them together
        would rebuild the paper whenever a comparison was added and would
        chain commands with ``&&``, which not every shell understands.

        Each revision's key goes into the command, so the command changes
        when what either revision contains does and DVC re-runs the stage.
        Without keys the only honest option for a revision that can move
        is to run every time.
        """
        desc = (
            f"Automatically generated from the '{self.name}' stage "
            "in calkit.yaml. Changes made here will be overwritten."
        )
        stages: dict[str, dict] = {}
        deps = self.dvc_deps + (extra_inputs or [])
        inputs = [
            path
            for path in deps
            if path not in (self.target_path, self.latexmkrc_path)
            and path not in self.component_copies
            and not path.startswith(".calkit/")
        ]
        # Changing the filter's script rebuilds the diff
        filter_deps = (
            [self.diff_filter.script_path] if self.diff_filter else []
        )
        for entry, (from_ref, to_ref), path in zip(
            self.diffs, self.diff_pairs, self.diff_paths
        ):
            name = calkit.latex.get_diff_stage_name(
                str(self.name), from_ref, to_ref
            )
            # A bare revision is compared with the working tree, like every
            # other stage reads it, so a change can be checked before it's
            # committed. Named for HEAD still, which is what it is once
            # committed.
            working = isinstance(entry, str)
            out: str | dict = path
            if self.diff_pdf_storage != "dvc":
                out = {path: {"cache": False}}
            cmd = (
                f"calkit latex diff -e {shlex.quote(self.environment)}"
                f" --no-check --from {shlex.quote(from_ref)}"
            )
            if not working:
                cmd += f" --to {shlex.quote(to_ref)}"
            # Named by content rather than by commit: a merge, a rebase, or
            # a commit to anything else makes a new commit without changing
            # the document, and would otherwise rewrite this command and
            # make the stage stale
            if revision_key is not None:
                key = revision_key(from_ref)
                if not working:
                    key += f"..{revision_key(to_ref)}"
                cmd += f" --revision-key {shlex.quote(key)}"
            # Built the way the document itself is, so a latexmkrc that sets
            # search paths or shell escape applies to the diff too
            if self.latexmkrc_path is not None:
                cmd += f" -r {shlex.quote(self.latexmkrc_path)}"
            for arg in self.latexmk_args:
                cmd += f" --latexmk-arg {shlex.quote(arg)}"
            for arg in self.latexdiff_args:
                cmd += f" --latexdiff-arg {shlex.quote(arg)}"
            if self.keep_diff_tex:
                cmd += " --keep-tex"
            if self.diff_filter is not None:
                script = self.diff_filter.script_path
                cmd += f" --filter-script {shlex.quote(script)}"
                if self.diff_filter.environment is not None:
                    env = self.diff_filter.environment
                    cmd += f" --filter-env {shlex.quote(env)}"
                for arg in self.diff_filter.args:
                    cmd += f" --filter-arg {shlex.quote(arg)}"
            # Each revision gets its own copies of any of these that are
            # tracked with DVC, since a checkout only has their pointers
            for input_path in inputs:
                cmd += f" --input {shlex.quote(input_path)}"
            # Named from the pair as written, so the output path is the
            # same on every branch
            cmd += (
                " --output-dir "
                f"{shlex.quote(calkit.latex.get_diff_dir(from_ref, to_ref))}"
            )
            cmd += f" {shlex.quote(self.target_path)}"
            # The keys cover what Git holds at each revision, so for two
            # fixed revisions nothing in the working tree is an input. One
            # that can move also reads the working tree's files, since a
            # DVC-tracked figure's content isn't in Git and only the
            # dependency catches a change to it.
            moving = working or calkit.latex.MOVING_REFS.intersection(
                {from_ref, to_ref}
            )
            stage: dict = {
                "cmd": cmd,
                "deps": (deps if moving else []) + filter_deps,
                "outs": [out],
                "desc": desc,
            }
            if self.wdir is not None:
                stage["wdir"] = self.wdir
            # Without keys the command holds only names, so there's nothing
            # for DVC to notice moving
            if moving and revision_key is None:
                stage["always_changed"] = True
            stages[name] = stage
        return stages

    @field_validator("diffs")
    @classmethod
    def _check_diffs(cls, v: list) -> list:
        for entry in v:
            if isinstance(entry, str):
                if not entry:
                    raise ValueError("A diff revision cannot be empty")
                continue
            if len(entry) != 2 or not all(entry):
                raise ValueError(
                    "A diff must be a pair of revisions like [v1, v2], or "
                    "a single revision to compare against the working tree"
                )
            if entry[0] == entry[1]:
                raise ValueError(
                    f"Diff [{entry[0]}, {entry[1]}] compares a revision "
                    "with itself"
                )
        return v

    @model_validator(mode="after")
    def _check_args_dont_set_managed_dirs(self) -> "LatexStage":
        """Reject latexmk dir flags in ``latexmk_args`` Calkit already manages.

        ``output_dir``/``aux_dir`` drive latexmk's ``-outdir``/``-auxdir``; a
        duplicate in ``latexmk_args`` would silently fight them, so make the
        conflict an error rather than a surprise.
        """
        managed = {
            "-outdir": "output_dir",
            "-output-directory": "output_dir",
            "-auxdir": "aux_dir",
            "-aux-directory": "aux_dir",
        }
        for arg in self.latexmk_args:
            field = managed.get(arg.split("=", 1)[0])
            if field is not None and getattr(self, field) is not None:
                raise ValueError(
                    f"latexmk option '{arg}' in latexmk_args conflicts with "
                    f"the '{field}' field; set one or the other, not both."
                )
        return self

    @property
    def pdf_path(self) -> str:
        """Path to the compiled PDF.

        Like ``target_path`` and every other Calkit path field, ``output_dir``
        is relative to the stage's working directory (its ``wdir``, defaulting
        to the project root), not the LaTeX source directory. The returned path
        is in that same frame, so it drops straight into ``dvc_outs``. When
        ``output_dir`` is set, the PDF is written to
        ``<output_dir>/<target stem>.pdf``; otherwise it sits next to the
        source ``.tex`` file. This mirrors where latexmk actually writes the
        PDF when a latexmkrc sets ``$out_dir`` -- see
        ``_warn_on_latexmkrc_out_dir_mismatch`` in ``calkit.pipeline``, which
        translates the (source-relative) ``$out_dir`` into this frame and warns
        when the two disagree.
        """
        target = Path(self.target_path)
        if self.output_dir is not None:
            out_base = Path(self.output_dir) / target.stem
        else:
            out_base = target
        return Path(os.path.normpath(out_base)).with_suffix(".pdf").as_posix()

    def make_build_args(self) -> list[str]:
        """Options for ``calkit latex build`` beyond the environment and
        target, so a build outside the pipeline, e.g., an editor's, can
        match the stage's.
        """
        args = []
        if self.latexmkrc_path is not None:
            args += ["-r", self.latexmkrc_path]
        else:
            # Only drive latexmk's output/aux directories when the user has not
            # supplied a latexmkrc; a CLI -outdir would override the rc's
            # $out_dir. With a latexmkrc, it stays authoritative (and the
            # output_dir drift lint in calkit.pipeline covers mismatches).
            if self.output_dir is not None:
                args += ["--output-dir", self.output_dir]
            if self.aux_dir is not None:
                args += ["--aux-dir", self.aux_dir]
        if self.verbose:
            args.append("--verbose")
        if self.force:
            args.append("-f")
        if not self.synctex:
            args.append("--no-synctex")
        for arg in self.latexmk_args:
            args += ["--latexmk-arg", arg]
        return args

    @property
    def dvc_cmd(self) -> str:
        # Quote user-controlled paths/args so spaces or shell metacharacters in
        # them don't corrupt the compiled DVC command.
        return "calkit latex build " + shlex.join(
            ["-e", self.environment, "--no-check"]
            + self.make_build_args()
            + [self.target_path]
        )

    # Project paths the document's components depend on, the files among
    # them it reads copies of, and whether it loads calkit.sty, set by
    # preprocess
    _component_paths: list[str] = PrivateAttr(default_factory=list)
    _copied_paths: list[str] = PrivateAttr(default_factory=list)
    # The fragments of files kept in Git it includes, which it depends on
    # rather than the whole files
    _fragments: list[FragmentInput] = PrivateAttr(default_factory=list)
    _loads_calkit: bool = PrivateAttr(default=False)

    def preprocess(
        self,
        project_dir: str | None,
        is_output: Callable[[str], bool],
        write_files: bool = False,
        is_exact_output: Callable[[str], bool] | None = None,
    ) -> None:
        """Read which components the document includes with calkit.sty's
        commands, since they're as much inputs as its source, and with
        ``write_files``, map them in beside it.

        Each is depended on where it's kept: the file, if it's there, stored
        with DVC, or a stage output, or the folder holding it, if that's
        stored with DVC or a stage output. A typo or a figure not made yet
        prints as ?? instead of stopping the pipeline. The copies read of
        files kept in Git are depended on too, which, unlike other copies,
        are there before the stage runs on any clone.
        """

        def exists(p: str) -> bool:
            return os.path.isfile(os.path.join(project_dir or "", p))

        def is_input(p: str) -> bool:
            return exists(p) or exists(p + ".dvc") or is_output(p)

        def folder_kept_elsewhere(p: str) -> str | None:
            parts = p.split("/")
            for i in range(1, len(parts)):
                folder = "/".join(parts[:i])
                if is_output(folder) or exists(folder + ".dvc"):
                    return folder
            return None

        document = os.path.join(
            project_dir or "", self.wdir or "", self.target_path
        )
        self._loads_calkit, components = calkit.latex.read_ck_usage(document)
        # Its commands can't compile without calkit.sty, e.g., a \ckvalue
        # typed into a document that never loaded it
        if (
            write_files
            and not self._loads_calkit
            and calkit.latex.load_package(document)
        ):
            self._loads_calkit, components = calkit.latex.read_ck_usage(
                document
            )
        paths = []
        copied = []
        self._fragments = []
        for c in components:
            named, _ = calkit.latex.component_path(c, lambda p: True)
            if named is None:
                continue
            folder = folder_kept_elsewhere(named)
            if folder is not None:
                paths.append(folder)
                continue
            rel, _ = calkit.latex.component_path(c, is_input)
            if rel is None:
                continue
            in_git = (
                exists(rel) and not exists(rel + ".dvc") and not is_output(rel)
            )
            copy_path = calkit.latex.get_copy_path(c, rel)
            if c.fragment is None or not in_git:
                paths.append(rel)
            elif calkit.latex.has_fragment(
                os.path.join(project_dir or "", rel), c.fragment
            ):
                # Not brought in, as from outside the project
                if not calkit.latex.is_in_project(rel, project_dir):
                    continue
                self._fragments.append(
                    FragmentInput(
                        kind="fragment",
                        path=self.path_from_wdir(rel),
                        name=c.fragment,
                    )
                )
            # One that isn't there, or can't be read, prints as ??, so the
            # stage depends on the whole file, or it would look up to date
            # with what the fragment held before
            else:
                paths.append(rel)
                continue
            if c.kind != "value" and in_git:
                copied.append(copy_path)
        # What it includes plainly, e.g., with \includegraphics, is as much
        # an input, e.g., a figure a stage exports, except the component
        # copies, which come after, so the order doesn't depend on whether
        # they've been written yet, and which detection leaves out
        wdir = self.wdir or ""
        for rel in calkit.latex.detect_inputs(
            self.target_path,
            wdir=os.path.join(project_dir or "", wdir),
            is_output=lambda p: is_output(posixpath.join(wdir, p)),
            is_exact_output=(
                None
                if is_exact_output is None
                else lambda p: is_exact_output(posixpath.join(wdir, p))
            ),
        ):
            paths.append(posixpath.normpath(posixpath.join(wdir, rel)))
        self._component_paths = list(dict.fromkeys(paths))
        self._copied_paths = list(dict.fromkeys(copied))
        if write_files and self._loads_calkit:
            calkit.latex.map_ck_components(document)

    def get_google_figures(
        self, project_dir: str | None, results: dict[str, str] | None = None
    ) -> list[calkit.google.Figure]:
        """The figures its document shows from Google files, e.g., with
        ``\\ckfigure[google-slides=<URL>]{figures/setup.png}``.

        ``results`` is for stages whose documents can name them.
        """
        import calkit.latex

        return calkit.latex.find_google_figures(
            posixpath.join(self.wdir or "", self.target_path), wdir=project_dir
        )

    @property
    def part_inputs(self) -> list[PartInput]:
        return super().part_inputs + self._fragments

    @property
    def component_copies(self) -> list[str]:
        """What the document reads its components from, relative to the
        stage's ``wdir``: ``calkit.sty`` and ``_calkit/values.tex`` beside
        it, and the copies of figures and tables kept in Git, or nothing if
        it doesn't load calkit.sty.

        Like cleaned notebooks, they're written before the pipeline runs or
        is checked, and kept out of Git. A figure a stage makes or DVC
        stores may only be copied after DVC checks the stage's dependencies
        are there, so the stage depends on the figure itself instead.
        """
        if not self._loads_calkit:
            return []
        folder = posixpath.dirname(self.target_path)
        components_dir = posixpath.join(folder, calkit.latex.COMPONENTS_DIR)
        return [
            posixpath.join(folder, calkit.latex.STYLE_FNAME),
            posixpath.join(components_dir, calkit.latex.VALUES_FNAME),
        ] + [posixpath.join(components_dir, p) for p in self._copied_paths]

    @property
    def found_paths(self) -> list[str]:
        """What the document reads that preprocessing found, relative to the
        stage's ``wdir``.
        """
        return [self.path_from_wdir(p) for p in self._component_paths]

    @property
    def dvc_deps(self) -> list[str]:
        # The copies the document reads, and what they're copied from, so it
        # builds after the stages making them, unless in a folder it declares
        declared = super().dvc_deps
        folders = tuple(d.rstrip("/") + "/" for d in declared)
        deps = (
            [self.target_path]
            + declared
            + [p for p in self.found_paths if not p.startswith(folders)]
            + self.component_copies
        )
        if self.latexmkrc_path is not None:
            deps.append(self.latexmkrc_path)
        return _unique_paths(deps)

    @property
    def dvc_outs(self) -> list[str | dict]:
        outs = super().dvc_outs
        out_path = self.pdf_path
        # If the PDF output is already in outs use that
        # Otherwise, create a DVC output from pdf_storage and add it to outs
        out_paths = []
        for out in outs:
            if isinstance(out, str):
                out_paths.append(out)
            elif isinstance(out, dict):
                out_paths.append(list(out.keys())[0])
        if out_path not in out_paths:
            if self.pdf_storage != "dvc":
                outs.append({out_path: {"cache": False}})
            else:
                outs.append(out_path)
        return outs


class QuartoStage(Stage):
    """A stage that renders a Quarto document.

    Calkit controls only what belongs on the CLI: which environment to
    render in, the target document, and (optionally) the output format and
    extra ``quarto render`` arguments. The output format(s) and any other
    rendering behavior are left to the document/``_quarto.yml`` metadata, so
    there is no redundancy between the pipeline definition and the doc.

    Outputs are declared explicitly via ``outputs`` rather than parsed out
    of the Quarto document, since a document can emit multiple formats to
    arbitrary paths. As with other stages, plain string outputs are
    DVC-cached by default; use a ``PathOutput`` to store an output with Git
    instead.

    It renders with ``calkit quarto render``, which checks Quarto comes from
    the stage's environment, or is a declared requirement, and resolves the
    values the document shows with the ``ckvalue`` shortcode first. A notebook
    rendered with ``--execute`` is depended on with its outputs stripped,
    like a notebook stage's, since rendering writes them back into it.
    Otherwise Quarto shows the outputs saved in it, so they're depended on
    too.
    """

    kind: Literal["quarto"] = "quarto"
    target_path: str = Field(
        description="Path to the Quarto document to render."
    )
    to: str | None = Field(
        default=None,
        description="Output format, passed to 'quarto render --to'. Defaults "
        "to what the document's metadata specifies.",
    )
    args: list[str] = Field(
        default=[], description="Extra arguments passed to 'quarto render'."
    )

    # The results files the document's ckvalue shortcodes read, and the
    # files its ckfigure, cktable, and ckinclude divs show, relative to the
    # project, set by
    # preprocess
    _value_paths: list[str] = PrivateAttr(default_factory=list)
    # The documents it embeds cells' outputs from, and outputs of the stages
    # that execute them, so it renders after them, relative to the project
    _embedded_paths: list[str] = PrivateAttr(default_factory=list)

    @property
    def source_document_path(self) -> str | None:
        return self.get_project_path(self.target_path)

    @property
    def is_notebook(self) -> bool:
        return self.target_path.endswith(".ipynb")

    @property
    def allows_machine_quarto(self) -> bool:
        """Whether Quarto from this machine is expected, as it is if the
        stage requires it, or the project does, which
        ``calkit quarto render`` reads itself.
        """
        import calkit.environments

        requirements = [
            r.model_dump(exclude_none=True) if isinstance(r, BaseModel) else r
            for r in self.requirements
        ]
        return calkit.environments.is_app_required(
            "quarto", {}, stage={"requirements": requirements}
        )

    @property
    def executes_notebook(self) -> bool:
        """Whether rendering executes the notebook, writing its outputs back
        into it. Execution enabled in its metadata instead isn't seen, so
        such a notebook is depended on with its outputs, which only means
        rerunning it after its cells are rerun interactively."""
        return (
            self.is_notebook
            and "--execute" in self.args
            and "--no-execute" not in self.args
        )

    @property
    def project_target_path(self) -> str:
        """The document's path relative to the project."""
        return posixpath.normpath(
            posixpath.join(self.wdir or "", self.target_path)
        )

    @property
    def cleaned_notebook_path(self) -> str:
        """The notebook with its outputs stripped, relative to the project."""
        from calkit.notebooks import get_cleaned_notebook_path

        return get_cleaned_notebook_path(self.project_target_path)

    def get_google_figures(
        self, project_dir: str | None, results: dict[str, str] | None = None
    ) -> list[calkit.google.Figure]:
        """The figures its document shows from Google files, e.g., with
        ``::: {.ckfigure src="figures/setup.png" google-slides="<URL>"}``.

        ``results`` is for stages whose documents can name them.
        """
        import calkit.quarto

        document = os.path.join(project_dir or "", self.project_target_path)

        def find(record: Callable[[str], None]) -> list[calkit.google.Figure]:
            record(document)
            text = calkit.quarto.read_document_text(document)
            if text is None or not calkit.quarto.has_components(text):
                return []
            figures = [
                calkit.google.get_figure(
                    c.path,
                    dict(c.options),
                    line=c.line,
                    document=self.project_target_path,
                )
                for c in calkit.quarto.extract_components(text)
                if c.kind == "figure"
            ]
            return [f for f in figures if f is not None]

        return calkit.google.get_cached_figures(
            ("quarto", os.path.abspath(document)), find
        )

    def preprocess(
        self,
        project_dir: str | None,
        is_output: Callable[[str], bool],
        write_files: bool = False,
        is_exact_output: Callable[[str], bool] | None = None,
    ) -> None:
        """Find the results files the document's ``ckvalue`` shortcodes read,
        and the documents it embeds cells' outputs from, since they're as
        much inputs as its source, and with ``write_files``, write the
        Quarto extension that shows the values.

        A malformed shortcode is left for ``calkit quarto render`` to report
        when the stage runs, rather than stopping the pipeline from
        compiling.
        """
        import calkit
        import calkit.quarto
        from calkit.markdown import MarkdownParseError, results_by_name

        def exists(p: str) -> bool:
            return os.path.isfile(os.path.join(project_dir or "", p))

        document = os.path.join(project_dir or "", self.project_target_path)
        text = calkit.quarto.read_document_text(document)
        self._value_paths = []
        self._embedded_paths = []
        if text is None:
            return
        if "embed" in text:
            self._embedded_paths = [
                p
                for p in calkit.quarto.extract_embedded_paths(
                    text, self.project_target_path, wdir=project_dir
                )
                if exists(p) or is_output(p)
            ]
        # The files its components show, which it renders after
        divs = (
            calkit.quarto.extract_components(text)
            if calkit.quarto.has_components(text)
            else []
        )
        # Except what it makes itself, e.g., a figure its code draws
        own_paths = [
            posixpath.normpath(posixpath.join(self.wdir or "", p))
            for p in self.dvc_out_paths
        ]
        self._value_paths = list(
            dict.fromkeys(
                d.path
                for d in divs
                if d.path
                and not any(
                    d.path == p or d.path.startswith(p.rstrip("/") + "/")
                    for p in own_paths
                )
                and (
                    exists(d.path)
                    or exists(d.path + ".dvc")
                    or is_output(d.path)
                )
            )
        )
        values = []
        if "ckvalue" in text or "ckrefval" in text:
            try:
                ck_info = calkit.load_calkit_info(
                    wdir=project_dir, read_only=True
                )
                values = calkit.quarto.extract_values(
                    text,
                    self.project_target_path,
                    results=results_by_name(ck_info),
                )
            except (MarkdownParseError, ValueError):
                values = []
        for value in values:
            if (
                exists(value.path)
                or exists(value.path + ".dvc")
                or is_output(value.path)
            ) and value.path not in self._value_paths:
                self._value_paths.append(value.path)
        if write_files and (values or divs):
            calkit.quarto.write_components(
                self.project_target_path, wdir=project_dir
            )

    @property
    def notebook_outputs(self) -> list[PathOutput]:
        """The stripped notebook it depends on, kept out of Git, as a notebook
        stage's is by default."""
        if not self.executes_notebook:
            return []
        return [PathOutput(path=self.cleaned_notebook_path, storage=None)]

    @property
    def dvc_cmd(self) -> str:
        # Dispatched to a job scheduler or another machine as other stages
        # are, with 'calkit quarto render' taking the place of the inner
        # xenv; with no runtime to activate there, it renders as is
        inner_xenv = f"calkit xenv -n {self.inner_environment} --no-check --"
        prefix = self.xenv_cmd
        environment = self.inner_environment
        if prefix == inner_xenv:
            prefix = ""
        elif prefix.endswith(inner_xenv):
            prefix = prefix[: -len(inner_xenv)].strip()
        elif prefix:
            environment = "_system"
        args = ["-e", environment, "--no-check"]
        if self.allows_machine_quarto:
            args.append("--allow-machine-quarto")
        args.append(self.target_path)
        if self.to is not None:
            args += ["--to", self.to]
        if self.args:
            args += ["--"] + self.args
        # Quoted for cmd.exe too, which DVC runs commands with on Windows
        cmd = "calkit quarto render " + " ".join(quote_arg(a) for a in args)
        return f"{prefix} {cmd}".strip()

    @property
    def dvc_deps(self) -> list[str]:
        document = (
            self.path_from_wdir(self.cleaned_notebook_path)
            if self.executes_notebook
            else self.target_path
        )
        deps = [document] + super().dvc_deps
        for path in self._value_paths + self._embedded_paths:
            path = self.path_from_wdir(path)
            if path not in deps:
                deps.append(path)
        return deps


class TypstStage(Stage):
    """A stage that compiles a Typst document to a PDF.

    It compiles with the project's folder as Typst's root, so the document
    and Calkit's library, written where each of its Typst files imports it
    from when the pipeline compiles, read the project's files by their
    paths relative to the project. Its inputs, without being listed, are
    the Typst files it imports or includes, the library, and the files
    they read with ``ckvalue``, ``ckfigure``, ``cktable``, and
    ``ckinclude``, or with Typst's own functions, e.g., ``image``, given
    the path as written. A file Calkit's functions read that isn't there
    and nothing makes shows as ``??``, or a placeholder, rather than
    stopping the compile.

    Typst comes from the stage's environment, e.g., ``typst`` in a Pixi or
    Conda one, or the machine's with ``_system``.
    """

    kind: Literal["typst"] = "typst"
    target_path: str = Field(description="Path to the .typ file to compile.")
    # Named for any output, since Typst can also write PNG, SVG, and HTML,
    # picking by the extension, though only PDF is taken for now
    output_path: str | None = Field(
        default=None,
        pattern=r"(?i)\.pdf$",
        description="Path to write the PDF to. Defaults to the target's, "
        "with a .pdf extension.",
    )
    args: list[str] = Field(
        default=[],
        description="Extra arguments passed to 'typst compile', e.g., "
        "['--input', 'draft=true'].",
    )
    output_storage: Literal["git", "dvc"] | None = Field(
        default="dvc", description="Where to store the resulting PDF."
    )

    # What the document reads, relative to the project, and what its
    # Calkit functions read that isn't there, set by preprocess
    _read_paths: list[str] = PrivateAttr(default_factory=list)
    _missing_paths: list[str] = PrivateAttr(default_factory=list)

    @property
    def source_document_path(self) -> str | None:
        return self.get_project_path(self.target_path)

    @property
    def built_document_path(self) -> str | None:
        return self.get_project_path(self.resolved_output_path)

    @property
    def project_target_path(self) -> str:
        """The document's path relative to the project."""
        return posixpath.normpath(
            posixpath.join(self.wdir or "", self.target_path)
        )

    @property
    def resolved_output_path(self) -> str:
        """The PDF's path relative to the stage's ``wdir``."""
        if self.output_path is not None:
            return self.output_path
        return posixpath.splitext(self.target_path)[0] + ".pdf"

    def preprocess(
        self,
        project_dir: str | None,
        is_output: Callable[[str], bool],
        write_files: bool = False,
        is_exact_output: Callable[[str], bool] | None = None,
    ) -> None:
        """Find the files the document and the Typst files it loads read,
        and with ``write_files``, write Calkit's library where they import
        it from, and the PDF's folder, since Typst doesn't make it.

        Each is depended on where it's kept: the file, if it's there,
        stored with DVC, or a stage output, or the folder holding it, if
        that's stored with DVC or a stage output, so the pipeline is the
        same on every clone.
        """
        import calkit
        import calkit.typst
        from calkit.markdown import results_by_name

        def exists(p: str) -> bool:
            return os.path.isfile(os.path.join(project_dir or "", p))

        def folder_kept_elsewhere(p: str) -> str | None:
            parts = p.split("/")
            for i in range(1, len(parts)):
                folder = "/".join(parts[:i])
                if is_output(folder) or exists(folder + ".dvc"):
                    return folder
            return None

        def read(p: str) -> str | None:
            try:
                with open(
                    os.path.join(project_dir or "", p), encoding="utf-8"
                ) as f:
                    return f.read()
            except (OSError, UnicodeDecodeError):
                return None

        self._read_paths = []
        self._missing_paths = []
        text = read(self.project_target_path)
        if text is None:
            return
        loaded = calkit.typst.extract_loaded_paths(
            text, self.project_target_path, wdir=project_dir
        )
        texts = {self.project_target_path: text}
        for p in loaded:
            texts[p] = read(p) or ""
        components = [
            c
            for t in texts.values()
            for c in calkit.typst.extract_components(t)
        ]
        results: dict[str, str] = {}
        if any(c.kind == "value" for c in components):
            try:
                results = results_by_name(
                    calkit.load_calkit_info(wdir=project_dir, read_only=True)
                )
            except ValueError:
                pass
        component_paths = [
            p
            for p in (
                calkit.typst.get_component_path(c, results) for c in components
            )
            if p
        ]
        libraries = [
            lib
            for p, t in texts.items()
            for lib in calkit.typst.get_library_paths(t, p)
        ]
        read_paths = [
            r
            for p, t in texts.items()
            for r in calkit.typst.extract_read_paths(t, p)
        ]
        paths = []
        for p in dict.fromkeys(component_paths + read_paths + loaded):
            folder = folder_kept_elsewhere(p)
            if folder is not None:
                paths.append(folder)
            elif exists(p) or exists(p + ".dvc") or is_output(p):
                paths.append(p)
            elif p in component_paths:
                self._missing_paths.append(p)
        self._read_paths = list(dict.fromkeys(paths + libraries))
        if write_files:
            for lib in dict.fromkeys(libraries):
                calkit.typst.write_library(lib, wdir=project_dir)
            pdf_dir = posixpath.dirname(
                posixpath.join(self.wdir or "", self.resolved_output_path)
            )
            if pdf_dir:
                os.makedirs(
                    os.path.join(project_dir or "", pdf_dir), exist_ok=True
                )

    @property
    def found_paths(self) -> list[str]:
        """What the document reads that preprocessing found, relative to the
        stage's ``wdir``.
        """
        return [self.path_from_wdir(p) for p in self._read_paths]

    @property
    def dvc_cmd(self) -> str:
        root = posixpath.relpath(".", posixpath.normpath(self.wdir or "."))
        words = [quote_arg(a) for a in ["--root", root] + self.args]
        # Only when something's missing, so the command is the same on every
        # clone that has what the document reads, separated by colons, which
        # Windows doesn't allow in names, and quoted for any shell, so paths
        # a shell would change even when quoted are left out
        missing = [
            p for p in self._missing_paths if not re.search(r'["$`:\\]', p)
        ]
        if missing:
            value = "calkit-missing=" + ":".join(sorted(missing))
            if re.search(r"[^\w./=:-]", value):
                value = f'"{value}"'
            words += ["--input", value]
        words += [
            quote_arg(self.target_path),
            quote_arg(self.resolved_output_path),
        ]
        return f"{self.xenv_cmd} typst compile {' '.join(words)}".strip()

    @property
    def dvc_deps(self) -> list[str]:
        declared = super().dvc_deps
        folders = tuple(d.rstrip("/") + "/" for d in declared)
        return _unique_paths(
            [self.target_path]
            + declared
            + [p for p in self.found_paths if not p.startswith(folders)]
        )

    @property
    def dvc_outs(self) -> list[str | dict]:
        outs = super().dvc_outs
        listed = [o if isinstance(o, str) else next(iter(o)) for o in outs]
        if self.resolved_output_path not in listed:
            if self.output_storage != "dvc":
                outs.append({self.resolved_output_path: {"cache": False}})
            else:
                outs.append(self.resolved_output_path)
        return outs


class MystStage(Stage):
    """A stage that builds a MyST project, or one document in it.

    Its target is the project's folder, i.e., where its ``myst.yml`` is,
    the ``myst.yml`` itself, or a document in the project, which builds
    only that document's exports, as ``myst build`` does given a file.
    It builds with ``calkit myst build``, which checks MyST comes from the
    stage's environment, or is a declared requirement, and works out the
    values its documents show and where what they show came from first.
    Its documents, their ``myst.yml``, and the files they show or include
    are found when the pipeline compiles, so they're inputs without being
    listed, and Calkit's MyST plugin is written then too.

    Its outputs are what ``myst build`` writes with its arguments, e.g.,
    ``_build/site`` for a site, and its exports where ``myst.yml`` or a
    document's front matter puts them, or ``_build/exports``, stored as
    ``output_storage`` says, unless ``outputs`` lists others.
    """

    kind: Literal["myst"] = "myst"
    target_path: str = Field(
        description="Path to the MyST project's folder, its myst.yml, or a "
        "document in it to build alone."
    )
    args: list[str] = Field(
        default=[],
        description="Extra arguments passed to 'myst build', e.g., ['--site'].",
    )
    output_storage: Literal["git", "dvc"] | None = Field(
        default="dvc",
        description="Where to store what it builds, unless outputs lists "
        "what it builds, or nowhere, as no output, if null.",
    )

    # The documents, their myst.yml, and the files they show or include,
    # and what it builds, unless outputs says, relative to the project, set
    # by preprocess
    _document_paths: list[str] = PrivateAttr(default_factory=list)
    _built_paths: list[str] = PrivateAttr(default_factory=list)
    # The project's documents, found with what it builds, and the project
    # both were just worked out for, which preprocessing then uses once
    _documents: list[str] | None = PrivateAttr(default=None)
    _built_for: str | None = PrivateAttr(default=None)

    @property
    def source_document_path(self) -> str | None:
        return self.get_project_path(self.target_path)

    @property
    def project_target_path(self) -> str:
        """The target's path relative to the project."""
        return posixpath.normpath(
            posixpath.join(self.wdir or "", self.target_path)
        )

    @property
    def allows_machine_myst(self) -> bool:
        """Whether MyST from this machine is expected, as it is if the stage
        requires it, or the project does, which ``calkit myst build`` reads
        itself.
        """
        import calkit.environments

        requirements = [
            r.model_dump(exclude_none=True) if isinstance(r, BaseModel) else r
            for r in self.requirements
        ]
        return calkit.environments.is_app_required(
            "myst", {}, stage={"requirements": requirements}
        )

    def set_built_paths(self, project_dir: str | None) -> None:
        """Set what it builds, from its arguments and its project's
        ``myst.yml`` and documents, unless ``outputs`` lists it, so other
        stages see these as outputs before preprocessing.
        """
        import calkit.myst

        self._built_for = os.path.abspath(project_dir or ".")
        self._documents = None
        self._built_paths = []
        myst_dir, document = calkit.myst.get_target_paths(
            self.project_target_path, wdir=project_dir
        )
        if myst_dir is None:
            return
        if document is None:
            self._documents = calkit.myst.find_documents(
                myst_dir, wdir=project_dir
            )
        if not self.outputs:
            self._built_paths = list(
                calkit.myst.get_build_outputs(
                    myst_dir,
                    document,
                    self.args,
                    wdir=project_dir,
                    documents=self._documents,
                )
            )

    @property
    def build_outputs(self) -> list[PathOutput]:
        """What it builds, so its storage can be respected."""
        return [
            PathOutput(path=p, storage=self.output_storage)
            for p in self._built_paths
        ]

    def get_google_figures(
        self, project_dir: str | None, results: dict[str, str] | None = None
    ) -> list[calkit.google.Figure]:
        """The figures its documents show from Google files, e.g., with a
        ``ckfigure`` directive's ``:google-slides: <URL>`` option.

        ``results`` maps declared results' names to their paths, which its
        values can name. A document that can't be read is left for
        ``calkit myst build`` to report.
        """
        import calkit.myst
        import calkit.quarto
        from calkit.markdown import MarkdownParseError

        myst_dir, document = calkit.myst.get_target_paths(
            self.project_target_path, wdir=project_dir
        )
        if myst_dir is None:
            return []
        documents = (
            [document]
            if document is not None
            else calkit.myst.find_documents(myst_dir, wdir=project_dir)
        )

        def find(record: Callable[[str], None]) -> list[calkit.google.Figure]:
            def read_text(p: str) -> str | None:
                path = os.path.join(project_dir or "", p)
                record(path)
                return calkit.quarto.read_document_text(path)

            figures = []
            for document in documents:
                # Even with no components, it may include files with them
                text = read_text(document)
                if text is None:
                    continue
                try:
                    components, _, _ = calkit.myst.extract_document(
                        text, document, read_text=read_text, results=results
                    )
                except (MarkdownParseError, ValueError, OSError):
                    continue
                for c in components:
                    if c.kind != "figure":
                        continue
                    figure = calkit.google.get_figure(
                        c.path,
                        dict(c.options),
                        line=c.line,
                        document=c.document or document,
                    )
                    if figure is not None:
                        figures.append(figure)
            return figures

        return calkit.google.get_cached_figures(
            (
                "myst",
                os.path.abspath(project_dir or "."),
                tuple(documents),
                tuple(sorted((results or {}).items())),
            ),
            find,
        )

    def preprocess(
        self,
        project_dir: str | None,
        is_output: Callable[[str], bool],
        write_files: bool = False,
        is_exact_output: Callable[[str], bool] | None = None,
    ) -> None:
        """Find the documents the project builds and the files they show or
        include, since they're as much inputs as its ``myst.yml``, and with
        ``write_files``, write Calkit's MyST plugin that shows them.

        A malformed directive or role is left for ``calkit myst build`` to
        report when the stage runs, rather than stopping the pipeline from
        compiling.
        """
        import calkit
        import calkit.myst
        import calkit.quarto
        from calkit.markdown import MarkdownParseError, results_by_name

        def exists(p: str) -> bool:
            return os.path.exists(os.path.join(project_dir or "", p))

        def read_text(p: str) -> str | None:
            return calkit.quarto.read_document_text(
                os.path.join(project_dir or "", p)
            )

        self._document_paths = []
        # Unless the pipeline just did, before collecting outputs
        if self._built_for != os.path.abspath(project_dir or "."):
            self.set_built_paths(project_dir)
        self._built_for = None
        myst_dir, document = calkit.myst.get_target_paths(
            self.project_target_path, wdir=project_dir
        )
        if myst_dir is None:
            return
        config_path = posixpath.normpath(posixpath.join(myst_dir, "myst.yml"))
        # Except what it makes itself, e.g., its build folder
        own_paths = [
            posixpath.normpath(posixpath.join(self.wdir or "", p))
            for p in self.dvc_out_paths
        ]
        paths = [config_path]
        shows = False
        try:
            documents = (
                [document] if document is not None else self._documents or []
            )
            results = None
            for document in documents:
                paths.append(document)
                text = read_text(document)
                if text is None:
                    continue
                if results is None:
                    ck_info = calkit.load_calkit_info(
                        wdir=project_dir, read_only=True
                    )
                    results = results_by_name(ck_info)
                components, roles, included = calkit.myst.extract_document(
                    text, document, read_text=read_text, results=results
                )
                shows = shows or bool(components or roles)
                paths += [c.path for c in components if c.path]
                paths += [v.path for _, _, v in roles if not v.ref]
                paths += included
        except (MarkdownParseError, ValueError, OSError):
            pass
        self._document_paths = [
            p
            for p in dict.fromkeys(paths)
            if not any(
                p == o or p.startswith(o.rstrip("/") + "/") for o in own_paths
            )
            and (exists(p) or exists(p + ".dvc") or is_output(p))
        ]
        if write_files and shows:
            calkit.myst.write_plugin(myst_dir, wdir=project_dir)

    @property
    def dvc_cmd(self) -> str:
        # Dispatched to a job scheduler or another machine as other stages
        # are, with 'calkit myst build' taking the place of the inner xenv;
        # with no runtime to activate there, it builds as is
        inner_xenv = f"calkit xenv -n {self.inner_environment} --no-check --"
        prefix = self.xenv_cmd
        environment = self.inner_environment
        if prefix == inner_xenv:
            prefix = ""
        elif prefix.endswith(inner_xenv):
            prefix = prefix[: -len(inner_xenv)].strip()
        elif prefix:
            environment = "_system"
        args = ["-e", environment, "--no-check"]
        if self.allows_machine_myst:
            args.append("--allow-machine-myst")
        args.append(self.target_path)
        if self.args:
            args += ["--"] + self.args
        # Quoted for cmd.exe too, which DVC runs commands with on Windows
        cmd = "calkit myst build " + " ".join(quote_arg(a) for a in args)
        return f"{prefix} {cmd}".strip()

    @property
    def dvc_outs(self) -> list[str | dict]:
        # Not an output at all without storage, as for a marimo app
        built: list[str | dict] = [
            self.path_from_wdir(p)
            if self.output_storage == "dvc"
            else {self.path_from_wdir(p): {"cache": False}}
            for p in self._built_paths
            if self.output_storage is not None
        ]
        return built + super().dvc_outs

    @property
    def dvc_deps(self) -> list[str]:
        deps = super().dvc_deps
        for path in self._document_paths:
            path = self.path_from_wdir(path)
            if path not in deps:
                deps.append(path)
        return deps


class JsonToLatexStage(Stage):
    kind: Literal["json-to-latex"] = "json-to-latex"
    outputs: list[str | PathOutput] = Field(  # type: ignore[assignment]
        default=[],
        description="Paths this stage produces.",
        json_schema_extra=_allow_null,
    )
    environment: str = "_system"
    command_name: str | None = Field(
        default=None,
        description="Name of the LaTeX command to define for each value.",
    )
    format: dict[str, str] | None = Field(
        default=None,
        description="Format strings for values, keyed by their JSON key.",
    )
    keys: list[str] = Field(
        default=[],
        description=(
            "Keys to expose to the document, dotted to reach into nested "
            "output, e.g., 'cases.a.cp'. Without any, every top-level key "
            "is exposed, which is fine for a results file written for the "
            "paper and unwieldy for one exported wholesale from an "
            "analysis."
        ),
    )

    @property
    def dvc_cmd(self) -> str:
        cmd = "calkit latex from-json"
        # Only the declared paths, since what's generated for the stage, e.g.,
        # its setup or schedule period file, isn't data
        for input_path in self.input_paths:
            cmd += f" {quote_literal_arg(input_path)}"
        for out in self.outputs:
            if isinstance(out, str):
                out_path = out
            elif isinstance(out, PathOutput):
                out_path = out.path
            cmd += f" --output {quote_literal_arg(out_path)}"
        if self.command_name is not None:
            cmd += f" --command {quote_literal_arg(self.command_name)}"
        for key in self.keys:
            cmd += f" --key {quote_literal_arg(key)}"
        # One arg per format rather than JSON, whose quotes neither shell's
        # quoting can carry unchanged on both
        for name, fmt in (self.format or {}).items():
            # Checked alone, so an error names it rather than the whole arg
            if not name or "=" in name:
                raise ValueError(
                    f"Format name {name!r} must be nonempty and without '='"
                )
            quote_literal_arg(name)
            try:
                cmd += f" --format {quote_literal_arg(f'{name}={fmt}')}"
            except ValueError:
                # Encoded, since a shell would change it, e.g., '$' in '$/kWh'
                encoded = base64.b64encode(fmt.encode()).decode()
                arg = quote_literal_arg(f"{name}={encoded}")
                cmd += f" --format-base64 {arg}"
        return cmd

    @model_validator(mode="after")
    def check_args_quotable(self) -> "JsonToLatexStage":
        # So calkit.yaml says why, rather than the pipeline failing to compile
        self.dvc_cmd
        return self

    @property
    def dvc_outs(self) -> list[str | dict]:
        """DVC outs should be stored with Git by default."""
        outs = []
        for out in self.outputs:
            if isinstance(out, str):
                outs.append({out: dict(cache=False, persist=False)})
            elif isinstance(out, PathOutput):
                outs.append(
                    {
                        out.path: dict(
                            cache=True if out.storage == "dvc" else False,
                            persist=not out.delete_before_run,
                        )
                    }
                )
        return outs


class QuestionsToLatexStage(Stage):
    """The project's questions and answers, rendered for a LaTeX document.

    Its inputs are the questions from ``calkit.yaml`` and every file they
    cite as evidence, added when the pipeline is compiled, so the output
    reruns when an answer or a value it reads changes.
    """

    kind: Literal["questions-to-latex"] = "questions-to-latex"
    outputs: list[str | PathOutput] = Field(  # type: ignore[assignment]
        default=[],
        description="Paths this stage produces.",
        json_schema_extra=_allow_null,
    )
    environment: str = "_system"
    command_name: str = Field(
        default="questions",
        description=(
            "Name of the LaTeX command the document quotes questions "
            "through, e.g., 'questions' for \\questions[staging.answer]."
        ),
    )
    wdir: None = Field(
        default=None,
        description="Not supported; the stage reads the project's "
        "calkit.yaml and evidence from the project root.",
    )

    @property
    def dvc_cmd(self) -> str:
        cmd = "calkit latex from-questions"
        for out in self.outputs:
            out_path = out if isinstance(out, str) else out.path
            cmd += f" --output {shlex.quote(out_path)}"
        return cmd + f" --command {shlex.quote(self.command_name)}"

    def get_file_parts(
        self, ck_info: dict, project_dir: str | None = None
    ) -> list[str]:
        import calkit.file_parts as file_parts

        return [
            file_parts.get_path(
                file_parts.CALKIT_YAML,
                "questions",
                file_parts.get_question_item(n, q),
            )
            for n, q in enumerate(ck_info.get("questions") or [], start=1)
        ]

    @property
    def dvc_outs(self) -> list[str | dict]:
        """Stored with Git by default, like other generated LaTeX."""
        outs: list[str | dict] = []
        for out in self.outputs:
            if isinstance(out, str):
                outs.append({out: dict(cache=False, persist=False)})
            elif isinstance(out, PathOutput):
                outs.append(
                    {
                        out.path: dict(
                            cache=out.storage == "dvc",
                            persist=not out.delete_before_run,
                        )
                    }
                )
        return outs


class ReferencesCheckStage(Stage):
    """Whether the references a document cites are real.

    Its inputs are the target document, the files it inputs, and the
    bibliographies it names, or ``calkit.yaml`` and the collections it
    declares if it names none, all found when the pipeline is compiled.
    Its outputs are that document's report, by default under
    ``.calkit/reference-checks``, and beside it the services' responses
    the report is based on. The responses are kept between runs and
    reused, since the services' answers change over time, so a rerun
    reproduces the report and asks only about what's new. One stage
    checks one document, so a project with two papers has one of these
    each and each goes out of date on its own.
    """

    kind: Literal["references-check"] = "references-check"
    outputs: list[str | PathOutput] = Field(  # type: ignore[assignment]
        default=[],
        description="Paths this stage produces.",
        json_schema_extra=_allow_null,
    )
    target_path: str = Field(
        description="What to check: a .tex or Markdown document, the PDF "
        "a stage builds from one, or a .bib file, whose every entry is "
        "checked."
    )
    environment: str = Field(
        default="_system",
        description="Where to run the check. Defaults to the system, "
        "which is where the Calkit running the pipeline already is.",
    )
    offline: bool = Field(
        default=False,
        description=(
            "Use only the recorded responses instead of calling out to "
            "Crossref, DataCite, OpenAlex, and arXiv, e.g., where the "
            "pipeline runs without a network."
        ),
    )
    wdir: None = Field(
        default=None,
        description="Not supported; the stage reads the project's "
        "calkit.yaml and documents from the project root.",
    )

    # What the check reads besides the document, set by preprocess
    _found_paths: list[str] = PrivateAttr(default_factory=list)

    def preprocess(
        self,
        project_dir: str | None,
        is_output: Callable[[str], bool],
        write_files: bool = False,
        is_exact_output: Callable[[str], bool] | None = None,
    ) -> None:
        """Find the files the document inputs and the bibliographies it
        names, including ones a stage makes that aren't there yet."""
        import calkit.references

        self._found_paths = calkit.references.get_input_paths(
            self.target_path, project_dir=project_dir, is_output=is_output
        )

    @property
    def report_path(self) -> str:
        """Where the report is written: the first declared output, or
        beside other generated files."""
        import calkit.references

        if not self.outputs:
            return calkit.references.get_report_path(self.target_path)
        out = self.outputs[0]
        return out if isinstance(out, str) else out.path

    @property
    def check_outputs(self) -> list[PathOutput]:
        """What the check writes that isn't declared, so its storage can be
        respected: the report, in Git, and the responses it's based on, in
        DVC and kept between runs, since they're reused.
        """
        import calkit.references

        responses_path = calkit.references.get_responses_path(self.report_path)
        declared = {
            out if isinstance(out, str) else out.path for out in self.outputs
        }
        outs = []
        if not self.outputs:
            outs.append(PathOutput(path=self.report_path, storage="git"))
        if responses_path not in declared:
            outs.append(
                PathOutput(
                    path=responses_path,
                    storage="dvc",
                    delete_before_run=False,
                )
            )
        return outs

    @property
    def dvc_cmd(self) -> str:
        import calkit.references

        responses_path = calkit.references.get_responses_path(self.report_path)
        cmd = (
            f"calkit check references {shlex.quote(self.target_path)}"
            f" --output {shlex.quote(self.report_path)}"
            f" --responses {shlex.quote(responses_path)}"
        )
        if self.offline:
            cmd += " --offline"
        # Empty for _system, but dispatches to a remote or scheduler env
        return f"{self.xenv_cmd} {cmd}".strip()

    def get_file_parts(
        self, ck_info: dict, project_dir: str | None = None
    ) -> list[str]:
        import calkit.file_parts as file_parts

        # Only a document naming no bibliography reads calkit.yaml, for the
        # collections it declares
        if "calkit.yaml" not in self._found_paths:
            return []
        return [
            file_parts.get_path(
                file_parts.CALKIT_YAML, "reference-collections"
            )
        ]

    @property
    def dvc_deps(self) -> list[str]:
        found = [p for p in self._found_paths if p != "calkit.yaml"]
        return _unique_paths([self.target_path] + super().dvc_deps + found)

    @property
    def dvc_outs(self) -> list[str | dict]:
        """Declared outputs, stored with Git by default since a report is
        small text, then what the check writes that isn't declared."""
        outs: list[str | dict] = []
        for out in list(self.outputs) + list(self.check_outputs):
            if isinstance(out, str):
                outs.append({out: dict(cache=False, persist=False)})
            elif isinstance(out, PathOutput):
                outs.append(
                    {
                        out.path: dict(
                            cache=out.storage == "dvc",
                            persist=not out.delete_before_run,
                        )
                    }
                )
        return outs


class MatlabStage(Stage):
    """A stage running MATLAB code, with ``calkit matlab`` in a MATLAB, MATLAB
    in Docker, or Octave environment, else with the MATLAB found by name
    where it runs, e.g., in a shell or a Docker image.
    """

    # Whether its inner environment is a MATLAB, MATLAB in Docker, or Octave
    # one, or a switch between them, resolved when the pipeline is compiled
    _in_matlab_env: bool = PrivateAttr(default=True)
    # Whether it may be a MATLAB in Docker one, the only kind whose check
    # 'calkit matlab' can skip, since 'calkit run' checked it
    _in_matlab_docker_env: bool = PrivateAttr(default=False)

    detect_inputs: bool | list[str] = Field(
        default=False,
        description="Detect the files the code reads, e.g., functions it calls, "
        "before it runs, so they needn't be listed "
        "in 'inputs'. A list of files detects from them instead. Detection "
        "reruns when the code or what it last detected changes.",
    )
    matlab_path: (
        RelativeChildPathString | list[RelativeChildPathString] | None
    ) = Field(
        default=None,
        description="Folders to put on the MATLAB path, relative to the "
        "stage's wdir, each with its subfolders, the first listed winning, "
        "in addition to its environment's, as 'env_add_path' says.",
    )
    env_add_path: EnvDefaultsMode = Field(
        default="merge",
        description="How to combine 'matlab_path' with the environment's "
        "'add_path'. "
        "'merge' (default) puts the stage's first, then the "
        "environment's; 'replace' uses the environment's only when the "
        "stage names none of its own; 'ignore' never uses the "
        "environment's.",
    )

    @property
    def matlab_path_list(self) -> list[str]:
        if self.matlab_path is None:
            return []
        if isinstance(self.matlab_path, str):
            return [self.matlab_path]
        return list(self.matlab_path)

    @property
    def finds_matlab(self) -> bool:
        """Whether it runs the MATLAB found by name where it runs."""
        return self.runs_in_shell or not self._in_matlab_env

    @property
    def inner_cmd(self) -> str:
        if not self._in_matlab_env:
            return super().inner_cmd
        cmd = f"calkit matlab -e {self.inner_environment}"
        if self._in_matlab_docker_env:
            cmd += " --no-env-check"
        for path in self.matlab_path_list:
            cmd += f" -p {quote_literal_arg(path)}"
        # Only when it isn't the default, as for scheduler options
        if self.env_add_path != "merge":
            cmd += f" --env-add-path {self.env_add_path}"
        return cmd

    def get_shell_cmd(self, matlab_cmd: str) -> str:
        """Return the command running MATLAB code with the MATLAB found by
        name, its folders added as ``genpath`` does.
        """
        # Reversed, since each goes on top, so the first listed wins, as
        # with 'calkit matlab'
        add_cmd = "".join(
            f"addpath(genpath('{path}')); "
            for path in reversed(self.matlab_path_list)
        )
        cmd = f"{self.xenv_cmd} matlab -noFigureWindows -batch".lstrip()
        return f'{cmd} "{add_cmd}{matlab_cmd}"'


class MatlabScriptStage(MatlabStage):
    kind: Literal["matlab-script"]
    script_path: RelativeChildPathString = Field(
        description="Path to the MATLAB script to run."
    )

    @property
    def dvc_deps(self) -> list[str]:
        return [self.script_path] + super().dvc_deps

    @property
    def dvc_cmd(self) -> str:
        if self.finds_matlab:
            return self.get_shell_cmd(f"run('{self.script_path}');")
        return f"{self.xenv_cmd} {quote_literal_arg(self.script_path)}"


class MatlabCommandStage(MatlabStage):
    kind: Literal["matlab-command"] = "matlab-command"
    command: str = Field(description="MATLAB command to run.")

    @property
    def dvc_cmd(self) -> str:
        # We need to escape quotes in the command
        matlab_cmd = self.command.replace('"', '\\"')
        if self.finds_matlab:
            return self.get_shell_cmd(matlab_cmd)
        return f'{self.xenv_cmd} -c "{matlab_cmd}"'


# What a shell takes to skip the user's startup files
NORC_ARGS = {"bash": " --noprofile --norc", "zsh": " -f", "sh": ""}


class ShellCommandStage(Stage):
    kind: Literal["shell-command"]
    command: str = Field(description="Shell command to run.")
    detect_inputs: bool | list[str] = Field(
        default=False,
        description="Detect the files the command reads, e.g., scripts it runs, "
        "before it runs, so they needn't be listed "
        "in 'inputs'. A list of files detects from them instead. Detection "
        "reruns when the command or what it last detected changes.",
    )
    shell: Literal["sh", "bash", "zsh"] = Field(
        default="bash", description="Shell in which to run the command."
    )

    @property
    def command_file_path(self) -> str | None:
        """Where a command the calling shell would expand is written.

        DVC runs a stage's command through a shell, which on POSIX expands
        ``$VAR`` and backticks before anything the stage runs in, e.g., a
        container, a job, or the environment's setup. Run from a file, the
        command is only read by the shell meant to run it. Iterated stages
        keep the command inline, since their arguments are filled into it.
        """
        if self.iterate_over is not None:
            return None
        if "$" not in self.command and "`" not in self.command:
            return None
        return posixpath.join(
            ".calkit", "stage-commands", f"{self.file_stem}.sh"
        )

    def write_command_file(self, wdir: str | None = None) -> str | None:
        """Write the command to its file, if it has one."""
        rel_path = self.command_file_path
        if rel_path is None:
            return None
        fpath = os.path.join(wdir, rel_path) if wdir else rel_path
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        content = self.command.rstrip("\n") + "\n"
        if os.path.isfile(fpath):
            with open(fpath) as f:
                if f.read() == content:
                    return rel_path
        with open(fpath, "w", newline="\n") as f:
            f.write(content)
        return rel_path

    @property
    def dvc_deps(self) -> list[str]:
        deps = super().dvc_deps
        command_file = self.command_file_path
        if command_file is not None:
            deps = [self.path_from_wdir(command_file)] + deps
        return deps

    @property
    def dvc_cmd(self) -> str:
        cmd = self.xenv_cmd
        # Without startup files; a POSIX sh run like this reads none anyway,
        # and refuses Bash's options for skipping them
        norc_args = NORC_ARGS[self.shell]
        command_file = self.command_file_path
        if command_file is not None:
            command_file = self.path_from_wdir(command_file)
            cmd += f" {self.shell}{norc_args} {command_file}"
            return cmd.strip()
        shell_cmd = self.command.replace('"', '\\"')
        cmd += f' {self.shell}{norc_args} -c "{shell_cmd}"'
        return cmd.strip()


class ShellScriptStage(Stage):
    kind: Literal["shell-script"]
    script_path: RelativeChildPathString = Field(
        description="Path to the shell script to run."
    )
    detect_inputs: bool | list[str] = Field(
        default=False,
        description="Detect the files the script reads, e.g., scripts it sources, "
        "before it runs, so they needn't be listed "
        "in 'inputs'. A list of files detects from them instead. Detection "
        "reruns when the script or what it last detected changes.",
    )
    args: list[str] = Field(
        default=[],
        description="Arguments passed to the script, each item one argument.",
    )
    shell: Literal["sh", "bash", "zsh"] = Field(
        default="bash", description="Shell in which to run the script."
    )

    @property
    def dvc_deps(self) -> list[str]:
        return [self.script_path] + super().dvc_deps

    @property
    def dvc_cmd(self) -> str:
        # For shell scripts on a plain scheduler env (no inner runtime),
        # hand the script straight to the scheduler submit command rather
        # than wrapping with xenv.
        if (
            self.scheduler is not None
            and self.inner_environment == self.outer_environment
        ):
            cmd = self.scheduler_cmd
            cmd += f" -- {self.script_path}"
            for arg in self.args:
                cmd += f" {quote_arg(arg)}"
            # Avoid duplicating the script path as both --dep and target.
            dep_txt = f"--dep {self.script_path} "
            if dep_txt in cmd:
                cmd = cmd.replace(dep_txt, "")
            return cmd
        cmd = self.xenv_cmd
        cmd += f" {self.shell}{NORC_ARGS[self.shell]} {self.script_path}"
        for arg in self.args:
            cmd += f" {quote_arg(arg)}"
        return cmd.strip()


class DockerCommandStage(Stage):
    kind: Literal["docker-command"]
    command: str = Field(
        description="Full command to run, including the 'docker run' call."
    )

    @property
    def dvc_cmd(self) -> str:
        return self.command


class CommandStage(Stage):
    kind: Literal["command"] = "command"
    command: str = Field(description="Command to run in the environment.")

    @property
    def dvc_cmd(self) -> str:
        return f"{self.xenv_cmd} {self.command}".strip()


class RScriptStage(Stage):
    kind: Literal["r-script"]
    script_path: RelativeChildPathString = Field(
        description="Path to the R script to run."
    )
    detect_inputs: bool | list[str] = Field(
        default=False,
        description="Detect the files the script reads, e.g., files it sources, "
        "before it runs, so they needn't be listed "
        "in 'inputs'. A list of files detects from them instead. Detection "
        "reruns when the script or what it last detected changes.",
    )
    args: list[str] = Field(
        default=[],
        description="Arguments passed to the script, each item one argument.",
    )

    @property
    def dvc_deps(self) -> list[str]:
        return [self.script_path] + super().dvc_deps

    @property
    def dvc_cmd(self) -> str:
        cmd = f"{self.xenv_cmd} Rscript {self.script_path}"
        for arg in self.args:
            cmd += f" {quote_arg(arg)}"
        return cmd.strip()


class JuliaScriptStage(Stage):
    kind: Literal["julia-script"] = "julia-script"
    script_path: RelativeChildPathString = Field(
        description="Path to the Julia script to run."
    )
    detect_inputs: bool | list[str] = Field(
        default=False,
        description="Detect the files the script reads, e.g., files it includes, "
        "before it runs, so they needn't be listed "
        "in 'inputs'. A list of files detects from them instead. Detection "
        "reruns when the script or what it last detected changes.",
    )
    args: list[str] = Field(
        default=[],
        description="Arguments passed to the script, each item one argument.",
    )

    @property
    def dvc_cmd(self) -> str:
        cmd = f'{self.xenv_cmd} "{self.script_path}"'
        for arg in self.args:
            cmd += f" {quote_arg(arg)}"
        return cmd

    @property
    def dvc_deps(self) -> list[str]:
        return [self.script_path] + super().dvc_deps


class JuliaCommandStage(Stage):
    kind: Literal["julia-command"] = "julia-command"
    command: str = Field(description="Julia command to run.")

    @property
    def dvc_cmd(self) -> str:
        # We need to escape quotes in the command
        julia_cmd = self.command.replace('"', '\\"')
        cmd = f'{self.xenv_cmd} -e "{julia_cmd}"'
        return cmd


# TODO: ``sbatch`` stages are deprecated; ``convert_sbatch_stages`` rewrites
# them into ``shell-script`` + ``scheduler:`` on pipeline compile. Once the
# new schema has had enough time to propagate in the wild, drop this class,
# the union entry, the ``plain_ok_kinds`` carve-out, and
# ``convert_sbatch_stages`` to remove the legacy complexity.
class SBatchStage(Stage):
    kind: Literal["sbatch"] = "sbatch"
    script_path: RelativeChildPathString = Field(
        description="Path to the script to submit."
    )
    args: list[str] = Field(
        default=[],
        description="Arguments passed to the script, each item one argument.",
    )
    sbatch_options: list[str] = Field(
        default=[], description="Options passed to sbatch."
    )
    log_path: str | None = Field(
        default=None, description="Path at which to write the job log."
    )
    log_storage: Literal["git", "dvc"] | None = Field(
        default="git", description="Where to store the job log."
    )

    @property
    def log_output(self) -> PathOutput:
        log_path = self.log_path
        if log_path is None:
            log_path = f".calkit/scheduler/logs/{self.name}"
            if self.iterate_over is not None:
                arg_names = []
                for item in self.iterate_over:
                    if isinstance(item.arg_name, list):
                        arg_names += item.arg_name
                    else:
                        arg_names.append(item.arg_name)
                log_path += "@" + ",".join(
                    f"{{{arg_name}}}" for arg_name in arg_names
                )
            log_path += ".out"
        return PathOutput(
            path=log_path,
            storage=self.log_storage,
            delete_before_run=False,
        )

    @property
    def dvc_deps(self) -> list[str]:
        return [self.script_path] + super().dvc_deps

    @property
    def dvc_outs(self) -> list[str | dict]:
        # All outputs must be persistent, since ``calkit slurm batch``
        # handles deletion
        outs = super().dvc_outs
        # Add log file output
        log_path = self.log_output.path
        if self.log_storage == "dvc":
            outs.append({log_path: {"cache": True, "persist": True}})
        else:
            outs.append({log_path: {"cache": False, "persist": True}})
        final_outs = []
        for out in outs:
            if isinstance(out, str):
                final_outs.append({out: {"persist": True}})
            elif isinstance(out, dict):
                k = list(out.keys())[0]
                v = out[k]
                v["persist"] = True
                final_outs.append({k: v})
        return final_outs

    @property
    def dvc_cmd(self) -> str:
        if self.scheduler is None:
            self.scheduler = StageSchedulerOptions()
        self.scheduler.options = self.sbatch_options + (
            self.scheduler.options or []
        )
        # Dedupe options but retain order
        deduped_options = []
        for opt in self.scheduler.options:
            if opt not in deduped_options:
                deduped_options.append(opt)
        self.scheduler.options = deduped_options
        self.scheduler.log_path = self.log_path
        self.scheduler.log_storage = self.log_storage
        cmd = self.scheduler_cmd
        cmd += f" -- {self.script_path}"
        for arg in self.args:
            cmd += f" {quote_arg(arg)}"
        # Remove the script path from deps for backward compatibility
        dep_txt = f"--dep {self.script_path} "
        if dep_txt in cmd:
            cmd = cmd.replace(dep_txt, "")
        return cmd


class NotebookCellOutput(Model):
    """A value, figure, or table one of a notebook's cells makes, which
    Calkit saves when the pipeline runs the notebook, so the notebook
    doesn't have to write it itself.
    """

    kind: Literal["value", "figure", "table"] = Field(
        description="What it is: a value, cited by the notebook's path, "
        "e.g., \\ckvalue{analysis.ipynb}{name}, or a figure or table, "
        "saved to 'output_path'."
    )
    cell_id: str | None = Field(
        default=None,
        description="ID of the cell it's saved after, which Jupyter and VS "
        "Code keep on the cell as it moves. A value with none is saved "
        "after the last cell.",
    )
    variable_name: str | None = Field(
        default=None,
        description="Name of the variable it's saved from: a value's name, "
        "e.g., a number or a dict of them, a figure, e.g., a Matplotlib "
        "figure, or a table, e.g., a DataFrame. A figure without one is "
        "the image the cell shows, and a table the result it shows, e.g., "
        "df.head() on its last line.",
    )
    output_path: str | None = Field(
        default=None,
        description="Where a figure or table is saved, in the format its "
        "extension says: a figure as PDF, PNG, SVG, or JPEG, and a table as "
        "LaTeX (.tex), CSV, Markdown, or JSON.",
    )
    format: str | None = Field(
        default=None,
        description="Python format spec for a table's numbers, e.g., '.3f'.",
    )
    storage: Literal["git", "dvc"] | None = Field(
        default=None,
        description="Where to store a figure or table. New figures are set "
        "to Git when added.",
    )
    model_config = ConfigDict(extra="forbid")

    @field_validator("output_path")
    @classmethod
    def normalize_output_path(cls, path: str | None) -> str | None:
        from calkit.notebooks import get_normalized_output_path

        return None if path is None else get_normalized_output_path(path)

    @model_validator(mode="after")
    def check_kind(self) -> "NotebookCellOutput":
        from calkit.notebooks import (
            CELL_OUTPUT_FIGURE_EXTS,
            CELL_OUTPUT_TABLE_EXTS,
        )

        name = self.variable_name
        if name is not None and not name.isidentifier():
            raise ValueError(f"'{name}' isn't a variable name")
        if self.cell_id is not None and not re.fullmatch(
            r"[A-Za-z0-9_-]+", self.cell_id
        ):
            raise ValueError(f"'{self.cell_id}' isn't a cell ID")
        if self.kind == "value":
            if name is None:
                raise ValueError("Name the variable to save as a value")
            if self.output_path or self.format or self.storage:
                raise ValueError(
                    "'output_path', 'format', and 'storage' don't apply to "
                    "values"
                )
            return self
        if self.output_path is None:
            raise ValueError(f"A {self.kind} needs an 'output_path'")
        check_path_relative_and_child_of_cwd(self.output_path)
        if "," in self.output_path:
            raise ValueError(f"'{self.output_path}' can't include a comma")
        # The shell running the stage's command would expand these, and
        # Windows expands a pair of %s, which a format has only one of
        for text, chars in ((self.output_path, '"$`%'), (self.format, '"$`')):
            unsafe = [c for c in chars if c in (text or "")]
            if unsafe or (text or "").count("%") > 1:
                raise ValueError(
                    f"'{text}' can't include {(unsafe or '%')[0]}"
                )
        ext = os.path.splitext(self.output_path)[1].lower()
        if self.kind == "figure":
            if self.variable_name is None and self.cell_id is None:
                raise ValueError(
                    f"Name the cell that shows {self.output_path}, or the variable "
                    "holding it"
                )
            if ext not in CELL_OUTPUT_FIGURE_EXTS:
                raise ValueError(
                    f"A figure is saved as one of "
                    f"{', '.join(CELL_OUTPUT_FIGURE_EXTS)}, not '{ext}'"
                )
            if self.format:
                raise ValueError("'format' only applies to tables")
            return self
        if ext not in CELL_OUTPUT_TABLE_EXTS:
            raise ValueError(
                f"A table is saved as one of "
                f"{', '.join(CELL_OUTPUT_TABLE_EXTS)}, not '{ext}'"
            )
        if self.variable_name is None and self.cell_id is None:
            raise ValueError(
                f"Name the cell that shows {self.output_path}, or the variable "
                "holding it"
            )
        if self.format:
            # Commas separate the fields of its command line argument
            if "," in self.format:
                raise ValueError(
                    "A table's format can't include a comma; use '_' to "
                    "group thousands"
                )
            try:
                format(1.5, self.format)
            except ValueError:
                raise ValueError(f"'{self.format}' isn't a format for numbers")
        return self

    @property
    def stored_with(self) -> Literal["git", "dvc"]:
        """Where a figure or table is stored, by extension unless set."""
        from calkit.core import DVC_EXTENSIONS

        if self.storage is not None:
            return self.storage
        ext = os.path.splitext(str(self.output_path))[1].lower()
        # Figures added before they defaulted to Git stay in DVC
        if self.kind == "figure" and ext != ".svg":
            return "dvc"
        return "dvc" if ext in DVC_EXTENSIONS else "git"

    def to_arg(self) -> str:
        """This output as ``calkit nb execute --output`` takes it."""
        fields = {
            "kind": self.kind,
            "cell_id": self.cell_id,
            "variable_name": self.variable_name,
            "output_path": self.output_path,
            "format": self.format,
        }
        return ",".join(f"{k}={v}" for k, v in fields.items() if v is not None)

    @classmethod
    def from_arg(cls, arg: str) -> "NotebookCellOutput":
        """Parse what ``to_arg`` writes, e.g.,
        ``kind=figure,cell_id=8b77d0aa,variable_name=fig,output_path=f.pdf``.
        """
        fields: dict[str, Any] = {}
        for part in arg.split(","):
            key, sep, val = part.partition("=")
            key = key.strip()
            if not sep or not key:
                raise ValueError(
                    f"Can't read '{arg}'; give it as, e.g., "
                    "'kind=value,cell_id=3f9a1c2e,variable_name=k'"
                )
            if key in fields:
                raise ValueError(f"'{key}' is given twice in '{arg}'")
            fields[key] = val.strip()
        return cls.model_validate(fields)


def get_resolved_notebook_parameters(parameters: dict, params: dict) -> dict:
    """A notebook stage's parameters as the pipeline runs it with them:
    ``{name}`` replaced by the project's parameter, and ranges expanded.
    """
    updated_params = {}
    for k, v in parameters.items():
        # If we have something like {var_name} in v, replace it with the
        # value from params
        if isinstance(v, str) and v.startswith("{") and v.endswith("}"):
            var_name = v[1:-1]
            if var_name in params:
                updated_params[k] = params[var_name]
            else:
                updated_params[k] = v
        else:
            updated_params[k] = v
        # Try parsing as a RangeIteration and expanding
        try:
            updated_params[k] = RangeIteration.model_validate(
                updated_params[k]
            ).values
        except ValidationError:
            pass
    return updated_params


class JupyterNotebookStage(Stage):
    """A stage that runs a Jupyter notebook.

    Notebooks need to be cleaned of outputs so they can be used as DVC
    dependencies. The ``status`` and ``run`` commands handle this
    automatically.
    """

    kind: Literal["jupyter-notebook"] = "jupyter-notebook"
    notebook_path: str = Field(description="Path to the notebook to execute.")
    detect_inputs: bool | list[str] = Field(
        default=False,
        description="Detect the files the notebook reads, e.g., local modules it imports, "
        "before it runs, so they needn't be listed "
        "in 'inputs'. A list of files detects from them instead. Detection "
        "reruns when the notebook or what it last detected changes.",
    )
    cleaned_ipynb_storage: Literal["git", "dvc"] | None = Field(
        default=None,
        description="Where to store the output-stripped notebook.",
    )
    executed_ipynb_storage: Literal["git", "dvc"] | None = Field(
        default="dvc", description="Where to store the executed notebook."
    )
    html_storage: Literal["git", "dvc"] | None = Field(
        default="dvc",
        description="Where to store the executed notebook as HTML.",
    )
    parameters: dict[str, Any] = Field(
        default={},
        description="Parameters injected into the notebook. A value like "
        "'{name}' is filled in from the project-level parameters.",
    )
    language: Literal["python", "matlab", "julia"] | None = Field(
        default=None,
        description="The notebook's language. Detected automatically if unset.",
    )
    cell_outputs: list[NotebookCellOutput] = Field(
        default=[],
        description="Values, figures, and tables the notebook's cells make, "
        "saved by Calkit when the notebook runs, so it doesn't have to "
        "write them. Only for Python notebooks.",
    )

    @model_validator(mode="after")
    def check_cell_outputs(self) -> "JupyterNotebookStage":
        values = [
            o.variable_name for o in self.cell_outputs if o.kind == "value"
        ]
        for name in set(values):
            if values.count(name) > 1:
                raise ValueError(f"Value '{name}' is saved more than once")
        paths = [
            o.output_path
            for o in self.cell_outputs
            if o.output_path is not None
        ]
        declared = [o if isinstance(o, str) else o.path for o in self.outputs]
        for path in paths:
            if paths.count(path) > 1:
                raise ValueError(f"{path} is saved from more than one cell")
            if path in declared:
                raise ValueError(
                    f"{path} is a cell output, so it can't be in 'outputs' too"
                )
        if self.cell_outputs and self.language not in (None, "python"):
            raise ValueError("Cell outputs are only saved from Python")
        return self

    def update_parameters(self, params: dict) -> None:
        """If we have any templated parameters, update those, e.g., from
        project-level parameters.

        This needs to happen before writing a DVC stage, so we can properly
        create JSON for the notebook.
        """
        self.parameters = get_resolved_notebook_parameters(
            self.parameters, params
        )

    @property
    def cleaned_notebook_path(self) -> str:
        from calkit.notebooks import get_cleaned_notebook_path

        return get_cleaned_notebook_path(self.notebook_path, as_posix=True)

    @property
    def executed_notebook_path(self) -> str:
        from calkit.notebooks import get_executed_notebook_path

        return get_executed_notebook_path(
            self.notebook_path,
            to="notebook",
            as_posix=True,
            parameters=self.parameters,
        )

    @property
    def html_path(self) -> str:
        from calkit.notebooks import get_executed_notebook_path

        return get_executed_notebook_path(
            self.notebook_path,
            to="html",
            as_posix=True,
            parameters=self.parameters,
        )

    @property
    def dvc_deps(self) -> list[str]:
        return [self.cleaned_notebook_path] + super().dvc_deps

    @property
    def dvc_cmd(self) -> str:
        cmd = (
            f"calkit nb execute --environment {self.inner_environment} "
            "--no-check"
        )
        if self.language is not None:
            cmd += f" --language {self.language}"
        if self.html_storage:
            cmd += " --to html"
        if self.parameters:
            # If we have parameters, we need to pass them as JSON, escaping
            # double quotes
            params_json = json.dumps(self.parameters)
            # Now base64 encode
            params_base64 = base64.b64encode(
                params_json.encode("utf-8")
            ).decode("utf-8")
            cmd += f' --params-base64 "{params_base64}"'
        for out in self.cell_outputs:
            cmd += f' --output "{out.to_arg()}"'
        cmd += f' "{self.notebook_path}"'
        if self.scheduler is not None:
            cmd = self.scheduler_cmd + " --command -- " + cmd
        return cmd

    @property
    def dvc_outs(self) -> list[str | dict]:
        outs = super().dvc_outs
        exec_nb_path = self.executed_notebook_path
        if self.executed_ipynb_storage:
            outs.append(
                {exec_nb_path: {"cache": self.executed_ipynb_storage == "dvc"}}
            )
        if self.html_storage:
            html_path = self.html_path
            outs.append(
                {html_path: {"cache": self.html_storage == "dvc"}},
            )
        for out in self.cell_output_paths:
            outs.append({out.path: {"cache": out.storage == "dvc"}})
        return outs

    @property
    def values_path(self) -> str:
        """Where the values its cells make are saved."""
        from calkit.notebooks import get_notebook_values_path

        return get_notebook_values_path(
            self.notebook_path, parameters=self.parameters
        )

    @property
    def cell_output_paths(self) -> list[PathOutput]:
        """The files its cell outputs are saved to: the values file, if
        any are values, and each figure and table.
        """
        outs = []
        if any(o.kind == "value" for o in self.cell_outputs):
            outs.append(PathOutput(path=self.values_path, storage="git"))
        for o in self.cell_outputs:
            if o.output_path is not None:
                outs.append(
                    PathOutput(path=o.output_path, storage=o.stored_with)
                )
        return outs

    @property
    def notebook_outputs(self) -> list[PathOutput]:
        """Return a list of special notebook outputs so their storage can be
        respected.
        """
        return [
            PathOutput(
                path=self.cleaned_notebook_path,
                storage=self.cleaned_ipynb_storage,
            ),
            PathOutput(
                path=self.executed_notebook_path,
                storage=self.executed_ipynb_storage,
            ),
            PathOutput(path=self.html_path, storage=self.html_storage),
        ] + self.cell_output_paths


class WordToPdfStage(Stage):
    kind: Literal["word-to-pdf"] = "word-to-pdf"
    word_doc_path: str = Field(
        description="Path to the Word document to convert."
    )
    environment: str = "_system"

    @property
    def source_document_path(self) -> str | None:
        return self.get_project_path(self.word_doc_path)

    @property
    def built_document_path(self) -> str | None:
        return self.get_project_path(self.out_path)

    @property
    def dvc_deps(self) -> list[str]:
        return [self.word_doc_path] + super().dvc_deps

    @property
    def out_path(self) -> str:
        return Path(
            self.word_doc_path.removesuffix(".docx") + ".pdf"
        ).as_posix()

    @property
    def dvc_outs(self) -> list[str | dict]:
        outs = super().dvc_outs
        out_path = self.out_path
        if out_path not in outs:
            outs.append(out_path)
        return outs

    @property
    def dvc_cmd(self) -> str:
        return (
            f'calkit office word-to-pdf "{self.word_doc_path}" '
            f'-o "{self.out_path}"'
        )


class ManualStepOpen(Model):
    """What a manual step opens.

    The app is always named, since the default app for a file differs
    between machines, e.g., Illustrator rather than Inkscape for an SVG.
    """

    app: str = Field(description="App to open, e.g., 'Inkscape'.")
    path: str | None = Field(
        default=None,
        description="File to open in it, e.g., the Inkscape SVG.",
    )


class ManualStepStage(Stage):
    """A step someone does manually, e.g., exporting a figure from
    Photoshop, which the pipeline asks for when its inputs change, e.g.,
    the Photoshop file.

    Its outputs are kept while it runs, since they're what the person
    replaces, and the step checks that they changed.
    """

    kind: Literal["manual-step"] = "manual-step"
    outputs: list[str | PathOutput] = Field(  # type: ignore[assignment]
        default=[],
        description="Paths this stage produces.",
        json_schema_extra=_allow_null,
    )
    message: str = Field(
        description=(
            "What to do, e.g., 'In Photoshop, export figures/wake-diagram.png'."
        )
    )
    open: ManualStepOpen | None = Field(
        default=None,
        description="App to open for the step, and the file to open in it.",
    )
    environment: str = "_system"

    @property
    def output_paths(self) -> list[str]:
        return [o if isinstance(o, str) else o.path for o in self.outputs]

    @property
    def dvc_outs(self) -> list[str | dict]:
        outs: list[str | dict] = []
        for out in self.outputs:
            if isinstance(out, str):
                outs.append({out: dict(persist=True)})
            elif isinstance(out, PathOutput):
                outs.append(
                    {out.path: dict(cache=out.storage == "dvc", persist=True)}
                )
        return outs

    @property
    def dvc_cmd(self) -> str:
        cmd = f"calkit manual-step --message {shlex.quote(self.message)}"
        if self.open is not None:
            cmd += f" --app {shlex.quote(self.open.app)}"
            if self.open.path is not None:
                cmd += f" --open {shlex.quote(self.open.path)}"
        for path in self.output_paths:
            cmd += f" --output {shlex.quote(path)}"
        return cmd


class AppExportStage(Stage):
    """A figure an app exports from the file it's drawn in, e.g., a PNG
    from an Inkscape SVG. Each app is its own kind, since what it takes and
    what it needs installed differ.

    A source no app can export without a person, e.g., a Photoshop file, is
    a manual step instead.
    """

    source_path: RelativeChildPathString = Field(
        description="The file to export from."
    )
    outputs: list[str | PathOutput] = Field(  # type: ignore[assignment]
        min_length=1,
        max_length=1,
        description="The file to export, whose extension says what format, "
        "e.g., 'figures/setup.png'.",
    )
    environment: str = "_system"
    # The environment its app runs in, rather than from the system, if any,
    # set when the pipeline is compiled
    _app_env: str | None = PrivateAttr(default=None)

    @property
    def output_path(self) -> str:
        out = self.outputs[0]
        return out if isinstance(out, str) else out.path

    @model_validator(mode="before")
    @classmethod
    def _check_has_output(cls, data: Any) -> Any:
        # Never implied, e.g., next to the source, since nothing else says
        # what format to export
        if isinstance(data, dict) and not data.get("outputs"):
            raise ValueError(
                "An export stage needs an output, whose extension says "
                "what format to export, e.g., 'figures/setup.png'"
            )
        return data

    @property
    def dvc_deps(self) -> list[str]:
        deps = super().dvc_deps
        if self.source_path not in deps:
            deps = [self.source_path] + deps
        return deps

    def get_app_versions(self) -> dict[str, str | None]:
        # The app runs from the system, so nothing else says which version
        # made the output, or else in its environment, which is asked
        import calkit
        from calkit.environments import get_stage_app_env_name
        from calkit.export import exporters

        env_name = None
        if self.environment != "_system":
            env_name = get_stage_app_env_name(
                {"kind": self.kind, "environment": self.environment},
                calkit.load_calkit_info().get("environments") or {},
            )
        return {
            e.name: e.version(env_name)
            for e in exporters()
            if e.kind == self.kind
        }


class InkscapeExportStage(AppExportStage):
    """A figure Inkscape exports from an SVG, e.g., a PNG or PDF.

    Inkscape runs from the system, unless the stage is in an environment
    with it, e.g., a Docker one, which it then runs in.
    """

    kind: Literal["inkscape-export"] = "inkscape-export"
    source_path: RelativeChildPathString = Field(
        description="The SVG to export from."
    )
    dpi: int | None = Field(
        default=None, description="Resolution of an exported PNG."
    )

    @model_validator(mode="after")
    def _check_paths(self) -> "InkscapeExportStage":
        from calkit.export import INKSCAPE

        INKSCAPE.check(self.source_path, self.output_path)
        return self

    @property
    def dvc_cmd(self) -> str:
        cmd = (
            f"calkit export inkscape {quote_path_arg(self.source_path)} "
            f"-o {quote_path_arg(self.output_path)}"
        )
        if self.dpi is not None:
            cmd += f" --dpi {self.dpi}"
        if self._app_env is not None:
            cmd += f" --env {quote_path_arg(self._app_env)}"
        return cmd


class GimpExportStage(AppExportStage):
    """A figure GIMP exports, flattened, from an XCF file, e.g., a PNG.

    GIMP runs from the system, unless the stage is in an environment with
    it, e.g., a Docker one, which it then runs in.
    """

    kind: Literal["gimp-export"] = "gimp-export"
    source_path: RelativeChildPathString = Field(
        description="The XCF file to export from."
    )

    @model_validator(mode="after")
    def _check_paths(self) -> "GimpExportStage":
        from calkit.export import GIMP

        GIMP.check(self.source_path, self.output_path)
        return self

    @property
    def dvc_cmd(self) -> str:
        cmd = (
            f"calkit export gimp {quote_path_arg(self.source_path)} "
            f"-o {quote_path_arg(self.output_path)}"
        )
        if self._app_env is not None:
            cmd += f" --env {quote_path_arg(self._app_env)}"
        return cmd


class PptxExportStage(AppExportStage):
    """Figures exported from slides in a PowerPoint file, e.g., PDFs or
    PNGs, each cropped to what's drawn on it.

    Its environment says which app exports them: LibreOffice in a Docker
    environment, e.g., one with the ``ghcr.io/calkit/libreoffice`` image,
    or the app a system environment requires, PowerPoint or LibreOffice.
    ``_system`` takes whichever is installed, so it can export differently
    from machine to machine.

    The figures, values, and tables the file's shapes are linked to, e.g.,
    with 'calkit:figures/rates.png?kind=figure' as a picture's alt text
    title, are put in first, so they're inputs too.
    """

    kind: Literal["pptx-export"] = "pptx-export"
    source_path: RelativeChildPathString = Field(
        description="The PowerPoint file to export from."
    )
    outputs: list[str | SlideOutput] = Field(  # type: ignore[assignment]
        min_length=1,
        description="Files to export, each with the slide it shows, e.g., "
        "{path: figures/setup.png, slide: 3}. A PDF without one shows "
        "every slide.",
    )
    dpi: int | None = Field(
        default=None, description="Resolution of an exported PNG."
    )
    trim: bool | None = Field(
        default=None,
        description="Crop each slide to what's drawn on it, which it does "
        "unless a PDF shows several or the whole deck.",
    )

    @property
    def slide_outputs(self) -> list[tuple[list[int] | None, str]]:
        """Each output's slides, or ``None`` for every one, and its path."""
        outs: list[tuple[list[int] | None, str]] = []
        for out in self.outputs:
            if isinstance(out, str) or out.slide is None:
                outs.append((None, out if isinstance(out, str) else out.path))
            else:
                slides = (
                    [out.slide] if isinstance(out.slide, int) else out.slide
                )
                outs.append((list(dict.fromkeys(slides)), out.path))
        return outs

    # Project paths the file's shapes are linked to, set by preprocess
    _linked_paths: list[str] = PrivateAttr(default_factory=list)

    def preprocess(
        self,
        project_dir: str | None,
        is_output: Callable[[str], bool],
        write_files: bool = False,
        is_exact_output: Callable[[str], bool] | None = None,
    ) -> None:
        """Read which files the deck's shapes are linked to, since they're
        as much inputs as the deck.

        Each is depended on where it's kept, as in a LaTeX document: the
        file, or the folder holding it, if that's stored with DVC or a stage
        output. One that's none of those is left for the export to report.
        """
        import calkit.pptx

        def exists(p: str) -> bool:
            return os.path.isfile(os.path.join(project_dir or "", p))

        paths = []
        for path in calkit.pptx.get_linked_paths(
            posixpath.join(self.wdir or "", self.source_path),
            project_dir=project_dir,
        ):
            parts = path.split("/")
            folder = next(
                (
                    "/".join(parts[:i])
                    for i in range(1, len(parts))
                    if is_output("/".join(parts[:i]))
                    or exists("/".join(parts[:i]) + ".dvc")
                ),
                None,
            )
            if folder is not None:
                paths.append(folder)
            elif exists(path) or exists(path + ".dvc") or is_output(path):
                paths.append(path)
        self._linked_paths = list(dict.fromkeys(paths))

    @property
    def dvc_deps(self) -> list[str]:
        declared = super().dvc_deps
        folders = tuple(d.rstrip("/") + "/" for d in declared)
        return _unique_paths(
            declared
            + [
                self.path_from_wdir(p)
                for p in self._linked_paths
                if not self.path_from_wdir(p).startswith(folders)
            ]
        )

    @model_validator(mode="after")
    def _check_paths(self) -> "PptxExportStage":
        from calkit.export import LIBREOFFICE

        for slides, path in self.slide_outputs:
            LIBREOFFICE.check(self.source_path, path)
            if slides is not None and (not slides or min(slides) < 1):
                raise ValueError("Slides are numbered from 1")
            if (
                slides is None or len(slides) != 1
            ) and not path.lower().endswith(".pdf"):
                raise ValueError(
                    f"'{path}' can show one slide, so give it a 'slide'"
                )
        return self

    @property
    def dvc_cmd(self) -> str:
        cmd = ""
        # A system environment can be another machine, so the command runs
        # there; any other is where the app runs, which the command reads,
        # as it does a system one with nothing else for 'xenv' to do
        if self._system_env is not None and not self._system_env_passive:
            if self.inner_environment != self.outer_environment:
                raise ValueError(
                    "Slides are exported by the app one environment "
                    f"provides, not '{self.environment}'"
                )
            cmd = self.xenv_cmd + " "
        # Quoted for cmd.exe too, which DVC runs commands with on Windows
        cmd += f"calkit export pptx {quote_path_arg(self.source_path)}"
        for slides, path in self.slide_outputs:
            spec = (
                path
                if slides is None
                else f"{','.join(map(str, slides))}={path}"
            )
            cmd += f" -o {quote_path_arg(spec)}"
        if self.dpi is not None:
            cmd += f" --dpi {self.dpi}"
        if self.trim is not None:
            cmd += " --trim" if self.trim else " --no-trim"
        if self.environment != "_system":
            cmd += f" --env {quote_path_arg(self.environment)}"
        # Linked files are named from the project, wherever the stage runs
        if self.wdir:
            root = posixpath.relpath(".", posixpath.normpath(self.wdir))
            cmd += f" --project-dir {quote_path_arg(root)}"
        return cmd

    def get_app_versions(self) -> dict[str, str | None]:
        # Which app exported it, and its version, from the environment
        import calkit
        from calkit.export import (
            get_slide_exporter,
            get_slide_exporter_version,
        )

        exporter, docker_env = get_slide_exporter(
            self.environment,
            ck_info=None
            if self.environment == "_system"
            else calkit.load_calkit_info(),
        )
        return {
            exporter.name: get_slide_exporter_version(exporter, docker_env)
        }


class MermaidExportStage(AppExportStage):
    """A diagram the Mermaid CLI draws from its text, e.g., a PDF for a
    paper.

    The CLI comes from its environment, an npm or Bun one with
    ``@mermaid-js/mermaid-cli`` in its package.json, so its version is
    locked with the project.
    """

    kind: Literal["mermaid-export"] = "mermaid-export"
    source_path: RelativeChildPathString = Field(
        description="The Mermaid file to draw, e.g., 'figures/setup.mmd'."
    )
    environment: str = Field(
        description="Name of the npm or Bun environment with the Mermaid "
        "CLI, i.e., '@mermaid-js/mermaid-cli'."
    )
    config_path: RelativeChildPathString | None = Field(
        default=None,
        description="Mermaid configuration JSON file, e.g., for its theme.",
    )

    @model_validator(mode="after")
    def _check_paths(self) -> "MermaidExportStage":
        from calkit.export import check_mermaid_paths

        check_mermaid_paths(self.source_path, self.output_path)
        return self

    @property
    def dvc_deps(self) -> list[str]:
        deps = super().dvc_deps
        if self.config_path and self.config_path not in deps:
            deps.append(self.config_path)
        return deps

    @property
    def dvc_cmd(self) -> str:
        # Dispatched to a job scheduler or another machine as other stages
        # are, with the export taking the place of the inner xenv
        inner_xenv = f"calkit xenv -n {self.inner_environment} --no-check --"
        prefix = self.xenv_cmd
        if prefix == inner_xenv:
            prefix = ""
        elif prefix.endswith(inner_xenv):
            prefix = prefix[: -len(inner_xenv)].strip()
        args = [self.source_path, "-o", self.output_path]
        args += ["--env", self.inner_environment]
        if self.config_path:
            args += ["--config", self.config_path]
        # Quoted for cmd.exe too, which DVC runs commands with on Windows
        cmd = "calkit export mermaid " + " ".join(
            quote_path_arg(a) for a in args
        )
        return f"{prefix} {cmd}".strip()

    def get_app_versions(self) -> dict[str, str | None]:
        # The CLI's version is in its environment's lock
        return {}


class GoogleExportStage(Stage):
    """A Google Workspace file exported to the project, which goes out of
    date when an input changes, or when the file is edited, which 'calkit
    status', 'calkit run', and 'calkit pull' check for.

    Each app's files have their own kind, since what they can be exported
    to, and how, differs.
    """

    # The kind of Google file it exports, as in ``calkit.google.FILE_KINDS``
    file_kind: ClassVar[str]
    url: str = Field(description="URL of the file.")
    outputs: list[str | PathOutput] = Field(  # type: ignore[assignment]
        min_length=1,
        description="Files to export it to, by extension, e.g., a PDF.",
    )
    environment: str = "_system"

    @model_validator(mode="before")
    @classmethod
    def _check_has_output(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("outputs"):
            raise ValueError(
                "A Google export needs an output, e.g., a PDF, to export to"
            )
        return data

    @model_validator(mode="after")
    def _check_paths(self) -> "GoogleExportStage":
        from calkit.google import (
            FILE_KINDS,
            get_export_mime_type,
            get_file_kind,
        )

        kind = get_file_kind(self.url)
        if kind != self.file_kind:
            raise ValueError(
                f"{self.url} is a {FILE_KINDS[kind].app} URL, so it's "
                f"exported by a '{FILE_KINDS[kind].stage_kind}' stage"
            )
        for out in self.outputs:
            if not self.is_slide_output(out):
                get_export_mime_type(
                    kind, out if isinstance(out, str) else out.path
                )
        return self

    def is_slide_output(self, out: str | PathOutput) -> bool:
        return False

    @property
    def file_id(self) -> str:
        from calkit.google import get_file_id

        return get_file_id(self.url)

    @property
    def canonical_url(self) -> str:
        """Its URL without extras, e.g., '?usp=sharing', so the command
        doesn't change with how it was copied.
        """
        from calkit.google import get_file_url

        return get_file_url(self.file_kind, self.file_id)

    @property
    def dvc_deps(self) -> list[str]:
        from calkit.google import get_edit_time_path

        deps = super().dvc_deps
        edit_time_path = self.path_from_wdir(get_edit_time_path(self.file_id))
        if edit_time_path not in deps:
            deps.append(edit_time_path)
        return deps

    @property
    def dvc_outs(self) -> list[str | dict]:
        # Kept while it runs, so an export identical to the last but for its
        # date can be left alone, rather than rerunning what depends on it
        outs: list[str | dict] = []
        for out in super().dvc_outs:
            if isinstance(out, str):
                outs.append({out: dict(persist=True)})
            else:
                outs.append(
                    {
                        path: dict(opts or {}, persist=True)
                        for path, opts in out.items()
                    }
                )
        return outs

    @property
    def dvc_cmd(self) -> str:
        from calkit.google import get_edit_time_path

        cmd = (
            f"calkit export {self.kind.removesuffix('-export')} "
            f"{quote_literal_arg(self.canonical_url)}"
        )
        for out in self.outputs:
            path = out if isinstance(out, str) else out.path
            cmd += f" -o {quote_literal_arg(path)}"
        # It runs in the wdir, but records the edit under the project
        if self.wdir is not None:
            edit_time_path = self.path_from_wdir(
                get_edit_time_path(self.file_id)
            )
            cmd += f" --edit-time-path {quote_literal_arg(edit_time_path)}"
        return cmd


class GoogleSlidesExportStage(GoogleExportStage):
    """A Google Slides presentation exported to the project, e.g., as a PDF
    or PowerPoint file, or one slide of it as a figure, a PDF or PNG cropped
    to what's drawn on it.

    Its images among its inputs, i.e., PNG, JPEG, or GIF figures, are put
    in first: each replaces the images whose alt text title links to it,
    e.g., 'calkit:figures/rates.png?kind=figure', keeping their place and
    size, or, if there are none, is added to the first slide with that
    title.

    Its text boxes and tables can show values and tables from its inputs
    too, linked the same way: a text box whose alt text title is, e.g.,
    'calkit:results/wake.json?kind=value&key=mean_deficit&format=.2f'
    shows that value, with the settings of the 'ckvalue' shortcode, and a
    table whose alt text title is, e.g.,
    'calkit:results/cases.csv?kind=table' shows that CSV's cells.
    """

    kind: Literal["google-slides-export"] = "google-slides-export"
    file_kind: ClassVar[str] = "presentation"
    url: str = Field(description="URL of the presentation.")
    outputs: list[str | GoogleSlideOutput] = Field(  # type: ignore[assignment]
        min_length=1,
        description="Files to export it to, by extension, e.g., a PDF, or a "
        "figure made from one slide, e.g., "
        "{path: figures/setup.pdf, slide: g2c3a1b9_0_12}.",
    )

    @model_validator(mode="after")
    def _check_slides(self) -> "GoogleSlidesExportStage":
        from calkit.google import get_slide_export_format

        for path in self.slide_outputs:
            get_slide_export_format(path)
            # A figure put in can't also be one exported, or it would
            # depend on itself
            if path in self.input_paths:
                raise ValueError(
                    f"{path} can't be both put in the presentation and "
                    "exported from it"
                )
        return self

    def is_slide_output(self, out: str | PathOutput) -> bool:
        return isinstance(out, GoogleSlideOutput) and out.slide is not None

    @property
    def slide_outputs(self) -> dict[str, str]:
        """The figures exported from slides, with their slides' IDs."""
        return {
            out.path: out.slide
            for out in self.outputs
            if isinstance(out, GoogleSlideOutput) and out.slide is not None
        }

    @property
    def figure_paths(self) -> list[str]:
        """The inputs put in the presentation, which are its images."""
        from calkit.google import FIGURE_MIME_TYPES

        return [
            path
            for path in self.input_paths
            if posixpath.splitext(path)[1].lower() in FIGURE_MIME_TYPES
        ]

    @property
    def exports_whole(self) -> bool:
        """Whether it exports the whole presentation, e.g., to a PDF, rather
        than only figures from its slides, which records what it shows.
        """
        return len(self.slide_outputs) < len(self.outputs)

    @property
    def dvc_outs(self) -> list[str | dict]:
        # What it shows, kept in Git for the hub to list, by the stage that
        # exports it whole, since several may export figures from its slides
        outs = super().dvc_outs
        if self.exports_whole:
            outs.append(
                {self.components_path: dict(cache=False, persist=True)}
            )
        return outs

    @property
    def components_path(self) -> str:
        """Where the figures, values, and tables it shows are recorded,
        relative to the stage's wdir.
        """
        from calkit.google import get_components_path

        return self.path_from_wdir(get_components_path(self.file_id))

    @property
    def dvc_cmd(self) -> str:
        from calkit.google import get_edit_time_path

        cmd = (
            f"calkit export {self.kind.removesuffix('-export')} "
            f"{quote_literal_arg(self.canonical_url)}"
        )
        slides = self.slide_outputs
        for out in self.outputs:
            path = out if isinstance(out, str) else out.path
            if path in slides:
                cmd += (
                    f" --slide {quote_literal_arg(path + '=' + slides[path])}"
                )
            else:
                cmd += f" -o {quote_literal_arg(path)}"
        for figure in self.figure_paths:
            cmd += f" --figure {quote_literal_arg(figure)}"
        # Others, e.g., results files, whose values it may show
        for path in self.input_paths:
            if path not in self.figure_paths:
                cmd += f" --input {quote_literal_arg(path)}"
        # It runs in the wdir, but records the edit under the project
        if self.wdir is not None:
            edit_time_path = self.path_from_wdir(
                get_edit_time_path(self.file_id)
            )
            cmd += f" --edit-time-path {quote_literal_arg(edit_time_path)}"
            if self.exports_whole:
                cmd += f" --components-path {quote_literal_arg(self.components_path)}"
        return cmd


class GoogleDrawingsExportStage(GoogleExportStage):
    """A Google Drawings file exported to the project as a figure, e.g., a
    PNG, SVG, or PDF.
    """

    kind: Literal["google-drawings-export"] = "google-drawings-export"
    file_kind: ClassVar[str] = "drawing"
    url: str = Field(description="URL of the drawing.")


class GoogleDocsExportStage(GoogleExportStage):
    """A Google Docs document exported to the project, e.g., as a PDF,
    Word, or Markdown file.
    """

    kind: Literal["google-docs-export"] = "google-docs-export"
    file_kind: ClassVar[str] = "document"
    url: str = Field(description="URL of the document.")
    comments: bool = Field(
        default=False,
        description="Whether to keep the document's comments in its Markdown.",
    )

    @property
    def dvc_cmd(self) -> str:
        return super().dvc_cmd + (" --comments" if self.comments else "")


class GoogleSheetsExportStage(GoogleExportStage):
    """A Google Sheets spreadsheet exported to the project, e.g., as an
    Excel file, or its first sheet as a CSV.
    """

    kind: Literal["google-sheets-export"] = "google-sheets-export"
    file_kind: ClassVar[str] = "spreadsheet"
    url: str = Field(description="URL of the spreadsheet.")


# Each kind of Google file's export stage, by file kind, e.g., 'drawing'
GOOGLE_EXPORT_STAGES: dict[str, type[GoogleExportStage]] = {
    "presentation": GoogleSlidesExportStage,
    "drawing": GoogleDrawingsExportStage,
    "document": GoogleDocsExportStage,
    "spreadsheet": GoogleSheetsExportStage,
}


class MarimoHtmlWasmStage(Stage):
    """A stage that exports a marimo notebook to a WebAssembly app.

    The app runs entirely in the browser via Pyodide, so it can be served
    as static files with no backend.

    marimo's export commands differ enough from each other that each gets
    its own stage kind and CLI command, rather than one kind with a format
    option whose other fields only apply to some of its values.

    marimo's own export is not self-contained: it requires the data an app
    reads to already sit in a ``public`` directory next to the notebook, and
    copies only that directory into the output. Assembling that is this
    stage's main job, and it happens in a build directory rather than
    in place, so nothing is generated in the project tree. Paths in ``include_paths`` are
    copied beneath ``public`` at their project-relative paths, so notebook
    code that reads ``mo.notebook_location() / "public" / "data.csv"`` works
    the same locally as it does in the browser.

    ``include_paths`` is deliberately separate from ``inputs`` because these
    files are published to the web, which should be opt-in per path rather
    than inferred from the dependency graph. They are dependencies too.
    """

    kind: Literal["marimo-html-wasm"] = "marimo-html-wasm"
    notebook_path: str = Field(
        description="Path to the marimo notebook to export."
    )
    # The layout file is named inside the notebook source
    # (``marimo.App(layout_file=...)``), so we can't detect it without
    # parsing Python, and a grid app silently degrades to a linear notebook
    # if it goes missing.
    layout_path: str | None = Field(
        default=None,
        description="Path to the notebook's layout file, if it has one.",
    )
    mode: Literal["run", "edit"] = Field(
        default="run",
        description="Whether the app runs its cells or opens as an editable "
        "notebook.",
    )
    show_code: bool = Field(
        default=False, description="Show the notebook's code in the app."
    )
    include_paths: list[str] = Field(
        default=[],
        description="Paths published with the app, readable from the "
        "notebook at 'public/<path>'. These are dependencies as well.",
    )
    output_dir: str = Field(
        description="Directory into which the app is exported."
    )
    output_storage: Literal["git", "dvc"] | None = Field(
        default="dvc", description="Where to store the exported app."
    )
    # A WASM export doesn't run the notebook, so we run it once beforehand to
    # keep a broken app from shipping green. That doubles the stage's runtime,
    # which isn't worth it for a notebook that takes a while and is already
    # executed elsewhere in the pipeline. Not named ``validate``, which
    # shadows a Pydantic attribute on the base model.
    validate_notebook: bool = Field(
        default=True,
        description="Run the notebook before exporting, to catch one that "
        "would fail in the browser.",
    )

    @model_validator(mode="after")
    def check_include_paths_have_a_stable_dep(self) -> MarimoHtmlWasmStage:
        """Reject an include pattern whose first segment is a glob.

        Dependencies are the pattern's longest non-glob parent, so a
        top-level pattern like ``*.csv`` leaves nothing to depend on, and
        silently dropping it would let DVC order this stage before whatever
        produces those files.
        """
        for path in self.include_paths:
            if not _non_glob_prefix(path):
                raise ValueError(
                    f"Included path '{path}' begins with a glob, leaving no "
                    "directory to depend on; put it under one, e.g. "
                    f"'data/{path}'"
                )
        return self

    @model_validator(mode="after")
    def check_export_options(self) -> MarimoHtmlWasmStage:
        """Reject options that contradict each other."""
        if self.mode == "edit" and self.show_code:
            raise ValueError(
                "Stage option 'show_code' is redundant with 'mode: edit', "
                "where code is always visible"
            )
        return self

    @property
    def dvc_deps(self) -> list[str]:
        deps = [self.notebook_path]
        if self.layout_path is not None:
            deps.append(self.layout_path)
        # A glob can't be a DVC dep, and expanding one at compile time would
        # yield no deps at all before the producing stage has ever run,
        # letting DVC order this stage first. Depend on the longest non-glob
        # parent instead: conservative, but stable and correctly ordered.
        for path in self.include_paths:
            dep = _non_glob_prefix(path)
            if dep not in deps:
                deps.append(dep)
        return deps + super().dvc_deps

    @property
    def dvc_outs(self) -> list[str | dict]:
        outs = super().dvc_outs
        if self.output_storage:
            outs.append(
                {self.output_dir: {"cache": self.output_storage == "dvc"}}
            )
        return outs

    @property
    def app_outputs(self) -> list[PathOutput]:
        """Return the exported app so its storage can be respected."""
        return [PathOutput(path=self.output_dir, storage=self.output_storage)]

    @property
    def dvc_cmd(self) -> str:
        cmd = (
            "calkit nb export-marimo-wasm --environment "
            f"{self.inner_environment} --no-check"
        )
        if self.mode != "run":
            cmd += f" --mode {self.mode}"
        if self.show_code:
            cmd += " --show-code"
        if not self.validate_notebook:
            cmd += " --no-validate"
        if self.layout_path is not None:
            cmd += f" --layout {shlex.quote(self.layout_path)}"
        for path in self.include_paths:
            cmd += f" --include {shlex.quote(path)}"
        cmd += f" -o {shlex.quote(self.output_dir)}"
        cmd += f" {shlex.quote(self.notebook_path)}"
        if self.scheduler is not None:
            cmd = self.scheduler_cmd + " --command -- " + cmd
        return cmd


class ProcedureStage(Stage):
    """A procedure carried out by a person, as a pipeline stage.

    Not everything can be automated. A sample prepared by hand, a rig
    switched on and read off, a survey administered: the work is real and
    everything downstream rests on it, but nothing in the pipeline knows
    whether it has happened. Declaring it as a stage puts a manual step
    where automated ones are: running the pipeline walks the person
    through the procedure's steps, prompting for whatever it asks them to
    record, and the run log becomes an output the next stage reads like
    any other.

    The log is a directory of one CSV per run, kept in Git rather than
    DVC, and never cleared before a run: earlier runs are data, not stale
    output. Declaring further ``outputs`` is allowed for a procedure that
    writes something else too, e.g., a file the instrument saves.
    """

    kind: Literal["procedure"] = "procedure"
    # A person in a room, not a runtime; nothing to activate
    environment: str = "_system"
    procedure_name: str = Field(
        description=(
            "Name of the procedure to carry out, as it is keyed under "
            "'procedures' in calkit.yaml."
        )
    )
    no_commit: bool = Field(
        default=False,
        description=(
            "Do not commit the run log after each step. The log is still "
            "written; only the commit per step is skipped."
        ),
    )
    # Set at compile time when the procedure is kept in its own file, so
    # editing the steps means the procedure should be carried out again.
    # Resolved rather than declared: which form a procedure takes is
    # calkit.yaml's business, not the stage's.
    _procedure_path: str | None = PrivateAttr(default=None)

    @property
    def log_dir(self) -> str:
        """Where ``calkit xproc`` writes this procedure's run logs."""
        return f".calkit/procedure-runs/{self.procedure_name}"

    @property
    def dvc_cmd(self) -> str:
        cmd = f"calkit xproc {shlex.quote(self.procedure_name)}"
        if self.no_commit:
            cmd += " --no-commit"
        return cmd

    def get_file_parts(
        self, ck_info: dict, project_dir: str | None = None
    ) -> list[str]:
        import calkit.file_parts as file_parts

        # A change to what the person is asked to do means it is a
        # different procedure, and the old run no longer stands for it
        return [
            file_parts.get_path(
                file_parts.CALKIT_YAML, "procedures", self.procedure_name
            )
        ]

    @property
    def dvc_deps(self) -> list[str]:
        deps = []
        if self._procedure_path is not None:
            deps.append(self._procedure_path)
        return deps + super().dvc_deps

    @property
    def dvc_outs(self) -> list[str | dict]:
        outs: list[str | dict] = [
            {self.log_dir: dict(cache=False, persist=True)}
        ]
        for out in super().dvc_outs:
            path = out if isinstance(out, str) else next(iter(out))
            if path != self.log_dir:
                outs.append(out)
        return outs


class MarkdownPdf(Model):
    """How a Markdown stage's file is built into a PDF.

    Pandoc turns it into LaTeX and LaTeX builds the PDF, both in one
    environment, e.g., Calkit's LaTeX image, which includes both, so their
    versions are pinned with it.
    """

    model_config = ConfigDict(extra="forbid")
    environment: str = Field(
        description="Environment that runs pandoc and LaTeX.",
    )
    output_path: RelativeChildPathString | None = Field(
        default=None,
        description="Where to write the PDF. Defaults to the Markdown "
        "file's path with a .pdf extension.",
    )
    template_path: RelativeChildPathString | None = Field(
        default=None, description="Pandoc template for the LaTeX."
    )
    filters: list[RelativeChildPathString] = Field(
        default=[], description="Pandoc Lua filters, applied in order."
    )
    args: list[str] = Field(
        default=[],
        description="Other pandoc arguments, e.g., "
        "'--shift-heading-level-by=-1'.",
    )
    storage: Literal["git", "dvc"] = Field(
        default="dvc", description="Where to store the PDF."
    )


class _MarkdownIncludesStage(Stage):
    """Fills in what a Markdown file includes from others: what a Markdown
    stage compiles to when its file has includes, rather than a kind to
    write.

    It depends on the parts of the files it includes, and has no outputs,
    since the file it writes to is also written by hand, and by a run, with
    the values and output of its other stages, which may not have run yet.
    """

    # Left out of the schema and docs, since no one writes it
    internal: ClassVar[bool] = True
    kind: Literal["markdown-includes"] = "markdown-includes"
    target_path: RelativeChildPathString = Field(
        description="Path to the Markdown file."
    )

    @property
    def dvc_cmd(self) -> str:
        path = shlex.quote(self.target_path)
        return f"calkit update markdown {path} --allow-missing"


class _MarkdownPdfStage(Stage):
    """A Markdown file built into a PDF with pandoc and LaTeX: what a
    Markdown stage's ``pdf`` compiles to, rather than a kind to write.

    Includes are filled from the files they name, which it depends on, and
    value markers from their results files, each linked to the question on
    the project's hub whose evidence cites it. The
    template gets the Calkit version and the project's URL as the
    ``calkit-version``, ``project-url``, and ``project`` variables.
    """

    # Left out of the schema and docs, since no one writes it
    internal: ClassVar[bool] = True
    kind: Literal["markdown-pdf"] = "markdown-pdf"
    target_path: RelativeChildPathString = Field(
        description="Path to the Markdown file."
    )
    pdf_path: RelativeChildPathString = Field(
        description="Where to write the PDF."
    )
    template_path: RelativeChildPathString | None = Field(
        default=None, description="Pandoc template for the LaTeX."
    )
    filters: list[RelativeChildPathString] = Field(
        default=[], description="Pandoc Lua filters, applied in order."
    )
    pandoc_args: list[str] = Field(
        default=[], description="Other pandoc arguments."
    )
    pdf_storage: Literal["git", "dvc"] = Field(
        default="dvc", description="Where to store the PDF."
    )

    @property
    def dvc_cmd(self) -> str:
        # Run by Calkit itself, which fills values and links them before
        # handing the file to pandoc and LaTeX in the environment
        q = shlex.quote
        cmd = (
            f"calkit latex from-markdown {q(self.target_path)}"
            f" -o {q(self.pdf_path)} -e {q(self.environment)} --no-check"
        )
        if self.template_path is not None:
            cmd += f" --template {q(self.template_path)}"
        for path in self.filters:
            cmd += f" --filter {q(path)}"
        for arg in self.pandoc_args:
            cmd += f" --pandoc-arg={q(arg)}"
        return cmd

    def get_file_parts(
        self, ck_info: dict, project_dir: str | None = None
    ) -> list[str]:
        import calkit.markdown

        # Its inputs are from its wdir, as DVC takes them
        fpath = os.path.join(
            project_dir or ".", self.wdir or "", self.target_path
        )
        return calkit.markdown.get_pdf_file_parts(
            fpath,
            self.target_path,
            ck_info,
            project_dir,
            uses_template=self.template_path is not None,
        )

    @property
    def dvc_deps(self) -> list[str]:
        deps = [self.target_path, *self.filters] + super().dvc_deps
        if self.template_path is not None:
            deps.append(self.template_path)
        return _unique_paths(deps)

    @property
    def dvc_outs(self) -> list[str | dict]:
        cache = self.pdf_storage == "dvc"
        return super().dvc_outs + [{self.pdf_path: {"cache": cache}}]


class MarkdownStage(Stage):
    """A stage sourced from a Markdown file's annotated code blocks.

    This stands in for however many stages the file declares. It is
    replaced by them at compile time (see
    ``calkit.markdown.expand_ck_info``), so nothing downstream needs to
    know Markdown was involved.

    ``inputs``, ``always_run``, ``frozen``, and ``scheduler`` apply to
    every stage the file's code blocks declare, and ``always_run`` and
    ``frozen`` to its images' exports too. A file can't iterate or declare
    outputs as a whole, since those belong to the individual stages in
    it, and its stages always run in the project root, where the scripts
    extracted from it are written.
    """

    kind: Literal["markdown"] = "markdown"
    # Named to match the other stages that compile a document, e.g. latex
    target_path: RelativeChildPathString = Field(
        description="Path to the Markdown file.",
    )
    # A Markdown stage never runs as itself, so it needs no environment of
    # its own; this is the fallback for blocks that don't name one.
    environment: str = Field(
        default="_system",
        description="Environment used by blocks that don't name one.",
    )
    inputs: list[StageInput] = Field(
        default=[],
        description="Paths every stage declared in the file depends on, in "
        "addition to any a block declares for itself.",
        json_schema_extra=_allow_null,
    )
    # Two stages can't produce the same path, so outputs are declared on
    # the blocks rather than the file; likewise iteration, which would
    # otherwise have to be defined for a file that runs as several stages.
    outputs: None = Field(  # type: ignore[assignment]
        default=None,
        description="Not supported; declare outputs on the file's blocks.",
    )
    iterate_over: None = Field(
        default=None,
        description="Not supported; markdown stages can't iterate.",
    )
    wdir: None = Field(
        default=None,
        description="Not supported; a Markdown file's stages run in the "
        "project root.",
    )
    pdf: MarkdownPdf | None = Field(
        default=None,
        description="Also build the file into a PDF with pandoc and LaTeX. "
        "A file that only builds a PDF needs no code blocks.",
    )

    @field_validator("target_path")
    @classmethod
    def check_target_path_is_markdown(cls, v: str) -> str:
        if not str(v).lower().endswith((".md", ".markdown")):
            raise ValueError(
                "Markdown stage 'target_path' must be a Markdown file "
                f"(.md or .markdown), got: {v}"
            )
        return v

    @property
    def source_document_path(self) -> str | None:
        return self.get_project_path(self.target_path)

    @property
    def built_document_path(self) -> str | None:
        if self.pdf is None:
            return None
        return self.get_project_path(
            self.pdf.output_path
            or posixpath.splitext(self.target_path)[0] + ".pdf"
        )

    @property
    def markdown_path(self) -> str:
        return Path(self.target_path).as_posix()

    @property
    def dvc_outs(self) -> list[str | dict]:
        # The outputs belong to the stages the file expands into
        return []


class Pipeline(Model):
    """The project's reproducible pipeline."""

    stages: dict[
        str,
        Annotated[
            (
                PythonScriptStage
                | LatexStage
                | QuartoStage
                | MystStage
                | TypstStage
                | JsonToLatexStage
                | QuestionsToLatexStage
                | ReferencesCheckStage
                | MatlabScriptStage
                | MatlabCommandStage
                | ShellCommandStage
                | ShellScriptStage
                | DockerCommandStage
                | CommandStage
                | RScriptStage
                | WordToPdfStage
                | ManualStepStage
                | InkscapeExportStage
                | GimpExportStage
                | PptxExportStage
                | MermaidExportStage
                | GoogleSlidesExportStage
                | GoogleDrawingsExportStage
                | GoogleDocsExportStage
                | GoogleSheetsExportStage
                | JupyterNotebookStage
                | JuliaScriptStage
                | JuliaCommandStage
                | SBatchStage
                | MapPathsStage
                | MarimoHtmlWasmStage
                | MarkdownStage
                | SkipJsonSchema[_MarkdownIncludesStage]
                | SkipJsonSchema[_MarkdownPdfStage]
                | ProcedureStage
            ),
            Discriminator("kind"),
        ],
    ] = Field(
        default_factory=dict,
        description=(
            "Stages to run, keyed by name. A project that has declared a "
            "pipeline but not yet written a stage has none, which is empty "
            "rather than invalid."
        ),
    )
    # Do not allow extra keys
    model_config = ConfigDict(extra="forbid")
    # The first stage using each part of a file, set by the pipeline
    # compiler, for saying which one names a part that isn't there
    _part_stages: dict[str, str] = PrivateAttr(default_factory=dict)

    @model_validator(mode="after")
    def set_stage_names(self) -> Pipeline:
        """Set the name field of each stage to match its key in the dict."""
        for stage_name, stage in self.stages.items():
            if stage.name is not None and stage.name != stage_name:
                raise ValueError(
                    f"Stage name '{stage.name}' does not match key "
                    f"'{stage_name}'"
                )
            stage.name = stage_name
        return self

    @model_validator(mode="after")
    def check_google_slides_exports(self) -> Pipeline:
        """Check only one stage exports each presentation whole, since that
        stage records what it shows.
        """
        whole: dict[str, str] = {}
        for stage_name, stage in self.stages.items():
            if not (
                isinstance(stage, GoogleSlidesExportStage)
                and stage.exports_whole
            ):
                continue
            other = whole.setdefault(stage.file_id, stage_name)
            if other != stage_name:
                raise ValueError(
                    f"Stages '{other}' and '{stage_name}' both export "
                    f"{stage.url} whole; export it from one of them"
                )
        return self

    def set_stage_scheduler_options(
        self, environments: dict[str, dict]
    ) -> None:
        """Validate and initialize scheduler (SLURM/PBS) options on stages.

        For each stage whose outer environment is a job scheduler (SLURM or
        PBS), this validates the environment configuration and sets
        ``stage.scheduler`` so the stage's ``xenv_cmd`` emits
        ``calkit scheduler batch``.

        Environment-level ``default_options`` are NOT merged into the stage
        here; the batch CLI applies them at submission time, which for a
        scheduler is the last moment before the job script is written.

        ``default_setup`` is merged here for a ``system`` environment,
        which has no submission step: compilation is the last moment before
        such a stage runs, so the merged chain goes into the command DVC
        records. A scheduler env's is still left to the batch CLI.
        """
        from calkit.environments import (
            SWITCH_KIND,
            env_can_be_outer,
            merge_setup_commands,
            switch_is_outer,
            system_env_locks_anything,
        )

        # Stage kinds that don't require a separate inner runtime, so they
        # can run on a plain (non-composite) scheduler env. Anything else
        # must use a composite env like ``<scheduler-env>:<inner-env>``.
        # ``sbatch`` is the legacy stage type; convert_sbatch_stages() should
        # run first, but it stays here as a safety net.
        plain_ok_kinds = {
            "shell-script",
            "shell-command",
            "command",
            "sbatch",
        }
        # Both scheduler kinds now emit ``calkit scheduler batch``.
        scheduler_kinds = {
            "slurm": "scheduler",
            "pbs": "scheduler",
        }
        for stage in self.stages.values():
            env_name = stage.outer_environment
            # An item's runtime, checked when the pipeline was compiled, which
            # has nowhere to run setup commands
            if (
                stage._item_environments
                and env_name == stage.inner_environment
            ):
                if stage.setup or stage.env_default_setup != "replace":
                    raise ValueError(
                        f"Stage '{stage.name}' sets 'setup' commands but "
                        f"runs in environment '{env_name}', which its items "
                        "pick among runtimes that have no setup step to run "
                        "them in; run it inside a 'system', 'slurm', or "
                        f"'pbs' environment, e.g., 'machine:{env_name}'"
                    )
                continue
            if (
                env_name not in ("_system", INLINE_ENVIRONMENT_NAME)
                and env_name not in environments
            ):
                raise ValueError(
                    f"Stage '{stage.name}' has outer environment "
                    f"'{stage.outer_environment}' which is not defined in "
                    "environments"
                )
            if (
                env_name == INLINE_ENVIRONMENT_NAME
                and stage.scheduler is not None
            ):
                raise ValueError(
                    f"Stage '{stage.name}' sets 'scheduler' options but runs "
                    "in the environment its script declares, which nothing "
                    "submits as a job; run it in a 'slurm' or 'pbs' "
                    "environment"
                )
            env = environments.get(stage.outer_environment, {})
            kind = env.get("kind")
            # Which option a switch picks is only known where the stage runs
            is_machine_switch = kind == SWITCH_KIND and switch_is_outer(
                env_name, environments
            )
            if kind == SWITCH_KIND and not is_machine_switch:
                if stage.inner_environment != stage.outer_environment:
                    raise ValueError(
                        f"Stage '{stage.name}' has outer environment "
                        f"'{env_name}', a switch between runtimes, which "
                        "can't wrap another environment"
                    )
            # Setup commands are run by whatever dispatches the stage, and
            # only these kinds dispatch one: the others hand the command to
            # a runtime that has no shell of its own to prepare. Reported
            # rather than ignored, since a stage whose setup silently never
            # ran is a stage that ran against the wrong toolchain. The
            # built-in '_system' env is included in that: it is compiled to
            # a bare command with nothing wrapping it, and a project that
            # needs setup is a project that should name its machine.
            if (
                (stage.setup or stage.env_default_setup != "replace")
                and kind not in ("system", "slurm", "pbs")
                and not is_machine_switch
            ):
                if env_name == "_system":
                    described = "the built-in '_system' environment"
                elif env_name == INLINE_ENVIRONMENT_NAME:
                    described = "the environment its script declares"
                else:
                    described = f"environment '{env_name}' of kind '{kind}'"
                raise ValueError(
                    f"Stage '{stage.name}' sets 'setup' commands but runs "
                    f"in {described}, which has no setup step to run them "
                    "in; use a 'system', 'slurm', or 'pbs' environment, "
                    "either directly or as the outer half of a composite "
                    "environment"
                )
            if kind == "system":
                # A system env names the machine, so it can wrap an inner
                # runtime the same way a scheduler env does.
                stage._system_env = stage.outer_environment
                # Merged here rather than by 'calkit xenv' at run time: a
                # system env has no submission step, so compilation is the
                # last moment before the stage runs, and resolving it here
                # puts the whole chain in the command DVC records.
                stage._system_env_setup = merge_setup_commands(
                    env.get("default_setup"),
                    stage.setup,
                    stage.env_default_setup,
                )
                stage._system_env_passive = not (
                    env.get("host")
                    or env.get("machine_id")
                    or stage._system_env_setup
                    or system_env_locks_anything(env)
                )
                if (
                    stage.inner_environment == stage.outer_environment
                    or stage._item_environments
                ):
                    continue
                inner_env = environments.get(stage.inner_environment)
                if inner_env is None:
                    raise ValueError(
                        f"Stage '{stage.name}' has inner environment "
                        f"'{stage.inner_environment}' that is not "
                        "defined in environments"
                    )
                if env_can_be_outer(stage.inner_environment, environments):
                    raise ValueError(
                        f"Stage '{stage.name}' has system outer environment "
                        f"'{stage.outer_environment}' and inner environment "
                        f"'{stage.inner_environment}' of kind "
                        f"'{inner_env.get('kind')}'; the inner environment "
                        "must be a runtime, not another machine or a job "
                        "scheduler"
                    )
                continue
            if kind not in scheduler_kinds and not is_machine_switch:
                continue
            # A switch of machines dispatches like a scheduler stage, and
            # 'calkit scheduler batch' runs it on whichever one it picks
            cli_alias = "scheduler"
            scheduler_label = (
                "machine switch" if is_machine_switch else str(kind).upper()
            )
            if (
                stage.kind not in plain_ok_kinds
                and not stage._item_environments
            ):
                if stage.inner_environment == stage.outer_environment:
                    raise ValueError(
                        f"Stage '{stage.name}' has kind '{stage.kind}' but "
                        f"environment '{stage.outer_environment}' is a "
                        f"{scheduler_label} env with no inner runtime; use "
                        f"a composite environment like "
                        f"'<{kind}-env>:<inner-env>'"
                    )
                inner_env = environments.get(stage.inner_environment)
                if inner_env is None:
                    raise ValueError(
                        f"Stage '{stage.name}' has inner environment "
                        f"'{stage.inner_environment}' that is not "
                        "defined in environments"
                    )
                if inner_env.get("kind") in scheduler_kinds or (
                    is_machine_switch
                    and env_can_be_outer(stage.inner_environment, environments)
                ):
                    raise ValueError(
                        f"Stage '{stage.name}' has {scheduler_label} outer "
                        f"environment '{stage.outer_environment}' and "
                        f"scheduler inner environment "
                        f"'{stage.inner_environment}'; the inner "
                        "environment must not be a job scheduler"
                    )
            if stage.scheduler is None:
                stage.scheduler = StageSchedulerOptions()
            stage._scheduler_cli_alias = cli_alias
            stage._scheduler_kind = kind
            # What a switch picks is known only where it runs, so its
            # defaults are merged then, but the stage's own setup goes in a
            # file, since a switch can pick this machine, which may run the
            # command through cmd.exe
            if is_machine_switch and stage.setup:
                stage._system_env_setup = list(stage.setup)

    def convert_sbatch_stages(self) -> dict[str, dict]:
        """Replace legacy ``sbatch`` stages with ``shell-script`` equivalents.

        Returns a dict mapping stage name → new stage data suitable for
        updating ``calkit.yaml`` (keys present only for converted stages).
        """
        converted = {}
        for name, stage in list(self.stages.items()):
            if stage.kind != "sbatch":
                continue
            sched_opts: dict = {}
            if stage.sbatch_options:
                sched_opts["options"] = list(stage.sbatch_options)
            if stage.log_path is not None:
                sched_opts["log_path"] = stage.log_path
            if stage.log_storage != "git":
                sched_opts["log_storage"] = stage.log_storage
            if stage.scheduler is not None:
                if stage.scheduler.env_default_options != "replace":
                    sched_opts["env_default_options"] = (
                        stage.scheduler.env_default_options
                    )
            # Setup commands belong to the stage. A legacy stage that wrote
            # them under 'scheduler' has already had them hoisted by
            # normalize_legacy_keys, so this reads them from one place and
            # writes them back to one place.
            stage_setup: dict = {}
            if stage.setup:
                stage_setup["setup"] = list(stage.setup)
            if stage.env_default_setup != "replace":
                stage_setup["env_default_setup"] = stage.env_default_setup
            new_stage = ShellScriptStage(
                kind="shell-script",
                name=name,
                environment=stage.environment,
                script_path=stage.script_path,
                args=stage.args,
                inputs=list(stage.inputs),
                outputs=list(stage.outputs),
                wdir=stage.wdir,
                always_run=stage.always_run,
                iterate_over=stage.iterate_over,
                description=stage.description,
                frozen=stage.frozen,
                scheduler=StageSchedulerOptions(**sched_opts)
                if sched_opts
                else StageSchedulerOptions(),
                **stage_setup,
            )
            new_stage._item_environments = stage._item_environments
            self.stages[name] = new_stage
            calkit_yaml_stage: dict = {
                "kind": "shell-script",
                "environment": stage.environment,
                "script_path": stage.script_path,
            }
            if stage.args:
                calkit_yaml_stage["args"] = list(stage.args)
            if stage.inputs:
                calkit_yaml_stage["inputs"] = [
                    (i.model_dump() if isinstance(i, BaseModel) else i)
                    for i in stage.inputs
                ]
            if stage.outputs:
                calkit_yaml_stage["outputs"] = [
                    (
                        o.model_dump(exclude_none=True)
                        if isinstance(o, BaseModel)
                        else o
                    )
                    for o in stage.outputs
                ]
            if sched_opts:
                calkit_yaml_stage["scheduler"] = sched_opts
            calkit_yaml_stage |= stage_setup
            if stage.wdir is not None:
                calkit_yaml_stage["wdir"] = stage.wdir
            if stage.always_run:
                calkit_yaml_stage["always_run"] = True
            if stage.description is not None:
                calkit_yaml_stage["description"] = stage.description
            if stage.frozen:
                calkit_yaml_stage["frozen"] = True
            if stage.iterate_over is not None:
                calkit_yaml_stage["iterate_over"] = [
                    it.model_dump(exclude_none=True)
                    for it in stage.iterate_over
                ]
            converted[name] = calkit_yaml_stage
        return converted

    def write_date_range_state(self, wdir: str | None = None) -> None:
        """Write the state of each stage's date-range periods, and remove
        what's left of those of stages that were renamed, deleted, or no
        longer keep any.
        """
        kept = set()
        for name, stage in self.stages.items():
            for iteration in stage.iterate_over or []:
                state_dir = iteration.write_date_range_state(name, wdir=wdir)
                if state_dir is not None:
                    kept.add(
                        os.path.normpath(os.path.join(wdir or ".", state_dir))
                    )
        for root in [".calkit/date-ranges", ".calkit/local/date-ranges"]:
            root_path = os.path.normpath(os.path.join(wdir or ".", root))
            for dirpath, dirnames, filenames in os.walk(root_path):
                if os.path.normpath(dirpath) in kept:
                    dirnames.clear()
                elif "period.json" in filenames:
                    _remove_period_file(dirpath, stop=root_path)

    def get_output_checks(
        self,
    ) -> tuple[Callable[[str], bool], Callable[[str], bool]]:
        """Functions saying whether a stage makes a project path, the first
        including by matching an iterated stage's output pattern, e.g.,
        ``plot-{n}.png``, and the second only as declared."""
        outputs: set[str] = set()
        patterns: list[re.Pattern[str]] = []
        for stage in self.stages.values():
            try:
                dvc_outs = stage.dvc_outs
            except Exception:
                continue
            for dvc_out in dvc_outs:
                path = (
                    next(iter(dvc_out))
                    if isinstance(dvc_out, dict)
                    else dvc_out
                )
                if not isinstance(path, str):
                    continue
                path = posixpath.normpath(
                    posixpath.join(stage.wdir or "", path)
                )
                if stage.iterate_over and "{" in path:
                    patterns.append(compile_output_template(path))
                elif "${" not in path:
                    outputs.add(path)

        def is_output(path: str) -> bool:
            return path in outputs or any(p.match(path) for p in patterns)

        return is_output, outputs.__contains__

    def preprocess_stages(
        self, project_dir: str | None, write_files: bool = False
    ) -> None:
        """Let each stage work out what it depends on from the project,
        telling it where the project is and what stages make.

        An iterated stage's outputs are patterns, e.g., ``plot-{n}.png``,
        which match whatever each iteration makes.
        """
        for stage in self.stages.values():
            # What a MyST stage builds is worked out from its project
            if isinstance(stage, MystStage):
                stage.set_built_paths(project_dir)
        is_output, is_exact_output = self.get_output_checks()
        for stage in self.stages.values():
            stage.preprocess(
                project_dir,
                is_output,
                write_files=write_files,
                is_exact_output=is_exact_output,
            )
        # A Quarto document embedding a notebook another stage executes waits
        # for that stage, which writes outputs into it without declaring it
        # as an output, through one it does declare, and depends on the
        # notebook without them, since Git can strip them
        executed: dict[str, list[str]] = {}
        for stage in self.stages.values():
            if isinstance(stage, QuartoStage) and stage.executes_notebook:
                for out in stage.outputs:
                    path = out if isinstance(out, str) else out.path
                    executed[stage.project_target_path] = [
                        stage.cleaned_notebook_path,
                        posixpath.normpath(
                            posixpath.join(stage.wdir or "", path)
                        ),
                    ]
                    break
        for stage in self.stages.values():
            if isinstance(stage, QuartoStage):
                stage._embedded_paths = list(
                    dict.fromkeys(
                        p
                        for path in stage._embedded_paths
                        for p in executed.get(path, [path])
                    )
                )

    def set_file_parts(
        self, ck_info: dict, project_dir: str | None = None
    ) -> list[str]:
        """Work out the parts of files each stage reads, returning them
        all, each once."""
        import calkit.file_parts as file_parts
        from calkit.pipeline import get_iteration_items, get_other_output_check

        is_output: Callable[[str], bool] | None = None
        parts: dict[str, None] = {}
        input_parts: list[tuple[Stage, dict[str, list[str]]]] = []
        self._part_stages = {}
        for name, stage in self.stages.items():
            stage._file_parts = stage.get_file_parts(
                ck_info, project_dir=project_dir
            )
            parts |= dict.fromkeys(stage._file_parts)
            if not stage.part_inputs:
                continue
            if is_output is None:
                checks = [
                    self.get_output_checks()[0],
                    get_other_output_check(project_dir),
                ]
                is_output = functools.cache(
                    lambda path: any(check(path) for check in checks)
                )
            items: list[dict] = [{}]
            if stage.iterate_over:
                items = list(
                    get_iteration_items(
                        {"iterate_over": stage.iterate_over},
                        params=ck_info.get("parameters"),
                    ).values()
                )
            deps = stage.get_input_parts(is_output, items)
            input_parts.append((stage, deps))
            for part in itertools.chain.from_iterable(deps.values()):
                self._part_stages.setdefault(part, name)
        # Parts whose paths only differ by case, e.g., for 't' and 'T', are
        # the same file on some machines, so their stages depend on the whole
        # of what they're from on all of them
        every = set(parts)
        for _, deps in input_parts:
            every.update(*deps.values())
        counts = Counter(p.casefold() for p in every)
        for with_parts, deps in input_parts:
            for dep, made in deps.items():
                if any(counts[p.casefold()] > 1 for p in made):
                    dep, _, _ = file_parts.parse_path(dep) or (dep, "", "")
                    made = []
                if dep not in with_parts._file_parts:
                    with_parts._file_parts.append(dep)
                parts |= dict.fromkeys(made)
        return list(parts)

    def resolve_procedure_paths(self, procedures: dict) -> None:
        """Tell procedure stages where their procedure is written down.

        A procedure is either inline in calkit.yaml or in a file of its
        own, and only the second gives a stage anything extra to depend
        on. Which form it takes is calkit.yaml's business, so the stage is
        told rather than asked to declare it.
        """
        for stage in self.stages.values():
            if not isinstance(stage, ProcedureStage):
                continue
            entry = (procedures or {}).get(stage.procedure_name)
            path = entry.get("path") if isinstance(entry, dict) else None
            # Assigned either way: a procedure moved back inline must not
            # leave the stage depending on a file that is no longer there
            stage._procedure_path = path if isinstance(path, str) else None

    def ensure_env_lock_paths_are_inputs(
        self, env_lock_fpaths: dict[str, list[str]]
    ) -> None:
        """Ensure each environment's lock file paths are inputs to its stages.

        An environment can have more than one: a ``uv`` environment's
        ``.python-version`` counts as part of its lock, since it is what
        pins the interpreter (``uv.lock`` records only a
        ``requires-python`` floor), and an environment that installs the
        project itself is locked to the project's own source.

        Both the stage's inner and outer environments are considered, so a
        SLURM/PBS env used as the outer half of a composite environment
        contributes its files as stage dependencies, as do those its items
        use, when they depend on their values.
        """

        def get_templated_fpath(
            fpath: str, env_name: str, template: str
        ) -> str:
            # The environment's name put back as it's written, e.g., '{env}'
            parts = fpath.split("/")
            for i, part in enumerate(parts):
                if part == env_name or part.startswith(env_name + "."):
                    parts[i] = template + part[len(env_name) :]
            return "/".join(parts)

        for _, stage in self.stages.items():
            fpaths = [
                fpath
                for env_name in (
                    stage.inner_environment,
                    stage.outer_environment,
                )
                for fpath in env_lock_fpaths.get(env_name, [])
            ]
            # An item only depends on its own environment's files when
            # they're named after it, as they usually are, so a skipped
            # item's needn't exist; otherwise on all of them
            templated = {
                tuple(
                    get_templated_fpath(p, n, stage.inner_environment)
                    for p in env_lock_fpaths.get(n, [])
                )
                for n in stage._item_environments
            }
            if len(templated) == 1:
                fpaths += templated.pop()
            else:
                fpaths += [
                    fpath
                    for env_name in stage._item_environments
                    for fpath in env_lock_fpaths.get(env_name, [])
                ]
            for fpath in fpaths:
                fpath = stage.path_from_wdir(fpath)
                if fpath not in stage.inputs:
                    stage.inputs.append(fpath)


def get_document_paths(stage: object) -> tuple[str | None, str | None]:
    """The document a stage, as calkit.yaml defines it, builds and the one
    file it builds it into, relative to the project, either None if it
    doesn't build one, e.g., a Quarto site has no one file.
    """
    models: dict[str, type[Stage]] = {
        "latex": LatexStage,
        "quarto": QuartoStage,
        "typst": TypstStage,
        "myst": MystStage,
        "markdown": MarkdownStage,
        "word-to-pdf": WordToPdfStage,
    }
    if not isinstance(stage, dict) or stage.get("kind") not in models:
        return None, None
    # Its environment doesn't change its paths, so one left out of a
    # hand-written stage doesn't hide its document
    try:
        model = models[stage["kind"]].model_validate(
            {"environment": "_system"} | stage
        )
    except ValueError:
        return None, None
    return model.source_document_path, model.built_document_path

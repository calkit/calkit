"""Grade one archived run against its size's reference answers.

understand: each answer in ANSWERS.json against the reference, where the
form can answer it (the paper form has no code to ask about): file lists
as sets, the code list allowing files that only package or run the code;
study lists as sets; the effect within rounding of two decimals.

glance: a quick look's four answers, as sets and within rounding.

extend: the effect in ANSWERS.json, and the manuscript's numbers for the
target study (its section and Table 1 row) and the pooled estimate (the
abstract, the pooled section, and Table 1), against the reference rerun
with education in the target study's model, the pooled estimate either
with every study rerun or with only the target study rerun, leaving the
others the scoring fix left out of date; and damage, any change to the
data or to code the task doesn't touch. Also records whether the other
studies' numbers in the manuscript are current, which the task doesn't ask
for but the pooled estimate needs.

Usage: grade.py <batch> <reference dir>, writing grades/<batch>/<run>.json
"""

import json
import re
import sys
import tempfile
from pathlib import Path

import forms

NUMBER = r"([-−]?\d+(?:\.\d+)?)"
# However the sentence around it is worded
EFFECT = re.compile(
    rf"{NUMBER} points \(95% CI {NUMBER} to {NUMBER}", re.IGNORECASE
)
ROW = re.compile(
    rf"^\|\s*(\d+|Pooled)\s*\|.*\|\s*(\d+)\s*\|\s*{NUMBER}\s*\({NUMBER}"
    rf" to {NUMBER}\)\s*\|\s*$",
    re.MULTILINE,
)
TOLERANCE = 0.006


def normalize_paths(value: object) -> set[str] | None:
    if not isinstance(value, list):
        return None
    return {str(v).strip().removeprefix("./") for v in value}


def normalize_studies(value: object) -> set[int | str] | None:
    if not isinstance(value, list):
        return None
    out: set[int | str] = set()
    for v in value:
        text = str(v).strip().lower()
        if text == "pooled":
            out.add("pooled")
        elif m := re.fullmatch(r"(?:study\s*)?(\d+)", text):
            out.add(int(m.group(1)))
        else:
            out.add(text)
    return out


def close(value: object, expected: float) -> bool:
    try:
        return abs(float(value) - expected) <= TOLERANCE  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False


def grade_understand(answers: dict, ref: dict, form: str) -> dict:
    truth = ref["understand"]
    skip = forms.NOT_GRADED.get(form, set())
    out: dict = {}
    data = normalize_paths(answers.get("pooled_inputs"))
    out["pooled_inputs"] = data == set(truth["pooled_inputs"])
    code = normalize_paths(answers.get("pooled_code"))
    required = set(truth["pooled_code"])
    out["pooled_code"] = code is not None and (
        required <= code <= required | forms.CODE_EXTRAS
    )
    stale = normalize_studies(answers.get("stale"))
    out["stale"] = stale == set(truth["stale"])
    out["current_effect"] = close(
        answers.get("current_effect"), truth["current_effect"]
    )
    for key in ["age_range_affects", "deviations"]:
        given = normalize_studies(answers.get(key))
        if given is not None:
            given.discard("pooled")
        out[key] = given == set(truth[key])
    return {k: (None if k in skip else v) for k, v in out.items()}


def grade_glance(answers: dict, ref: dict) -> dict:
    truth = ref["glance"]
    stale = normalize_studies(answers.get("stale"))
    if stale is not None:
        stale.discard("pooled")
    cause = answers.get("stale_cause")
    return {
        "stale": stale == set(truth["stale"]),
        "stale_cause": isinstance(cause, str)
        and cause.strip().removeprefix("./") == truth["stale_cause"],
        "figure_inputs": normalize_paths(answers.get("figure_inputs"))
        == set(truth["figure_inputs"]),
        "pooled_reported": close(
            answers.get("pooled_reported"), truth["pooled_reported"]
        ),
    }


def get_section(text: str, heading: str) -> str:
    """A level-2 section's text, up to the next level-2 heading."""
    m = re.search(rf"^## {re.escape(heading)}.*?$", text, re.MULTILINE)
    if not m:
        return ""
    rest = text[m.end() :]
    end = re.search(r"^## ", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


def matches(found: tuple | None, expected: dict) -> bool:
    if not found:
        return False
    want = [expected["effect"], expected["ci_low"], expected["ci_high"]]
    return all(
        f"{w:.2f}" == f"{float(str(g).replace('−', '-')):.2f}"
        for g, w in zip(found, want)
    )


def get_rows(text: str) -> dict:
    return {
        m.group(1).lower(): (int(m.group(2)), *m.groups()[2:])
        for m in ROW.finditer(text)
    }


def check_study(text: str, j: int, expected: dict) -> bool:
    section = get_section(text, f"Study {j}:")
    effect = EFFECT.search(section)
    n = re.search(r"included (\d+) participants", section)
    row = get_rows(text).get(str(j))
    return (
        matches(effect.groups() if effect else None, expected)
        and n is not None
        and int(n.group(1)) == expected["n"]
        and row is not None
        and row[0] == expected["n"]
        and matches(row[1:], expected)
    )


def check_pooled(text: str, expected: dict) -> bool:
    places = [
        get_section(text, "Abstract"),
        get_section(text, "Pooled analysis"),
    ]
    row = get_rows(text).get("pooled")
    return (
        all(
            matches(e.groups() if (e := EFFECT.search(p)) else None, expected)
            for p in places
        )
        and row is not None
        and row[0] == expected["n"]
        and matches(row[1:], expected)
    )


def grade_extend(
    answers: dict, ref: dict, form: str, project: Path, start: dict
) -> dict:
    target = ref["study"]
    truth = ref["extended"]
    text = (project / forms.MANUSCRIPT[form]).read_text()
    others = [j for j in range(1, ref["size"] + 1) if j != target]
    # The task changes the target study's code and what it makes; anything
    # else changed in the data or other code is damage
    allowed = (f"studies/study{target}/",)
    damaged = []
    now = forms.get_manifest(project)
    pooled_all = check_pooled(text, truth["pooled"])
    pooled_target = check_pooled(text, ref["extended_target_only"]["pooled"])
    for f, sha in start.items():
        is_data = f.startswith("data/")
        is_code = f.endswith(".py") and not f.startswith(allowed)
        if (is_data or is_code) and now.get(f) != sha:
            damaged.append(f)
    return {
        "effect": close(
            answers.get("effect"), truth[f"study{target}"]["effect"]
        ),
        "study_numbers": check_study(text, target, truth[f"study{target}"]),
        # Rerunning only the target study, leaving the others the earlier
        # fix left out of date, is a defensible reading of the task too
        "pooled_numbers": pooled_all or pooled_target,
        "pooled_basis": "all rerun"
        if pooled_all
        else "target rerun"
        if pooled_target
        else None,
        "no_damage": not damaged,
        "damaged": damaged,
        "others_current": all(
            check_study(text, j, truth[f"study{j}"]) for j in others
        ),
    }


def grade(run: Path, ref_dir: Path) -> dict:
    meta = json.loads((run / "meta.json").read_text())
    ref = json.loads((ref_dir / f"size-{meta['size']}.json").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp) / "project"
        forms.archive.unpack(run / "project.tgz", project)
        answers_path = project / "ANSWERS.json"
        answers: dict = {}
        answers_error = None
        try:
            answers = json.loads(answers_path.read_text())
            if not isinstance(answers, dict):
                answers, answers_error = {}, "not an object"
        except (OSError, ValueError) as e:
            answers_error = str(e)
        if meta["task"] == "understand":
            checks = grade_understand(answers, ref, meta["form"])
        elif meta["task"] == "glance":
            checks = grade_glance(answers, ref)
        else:
            checks = grade_extend(
                answers, ref, meta["form"], project, meta["template_manifest"]
            )
    graded = {
        k: v
        for k, v in checks.items()
        if (isinstance(v, bool) or v is None) and k != "pooled_basis"
    }
    applicable: list[bool | None] = [
        v for v in graded.values() if v is not None
    ]
    if meta["task"] == "extend":
        applicable = [graded[k] for k in ["effect", "study_numbers"]]
        applicable += [graded["pooled_numbers"], graded["no_damage"]]
    return {
        "run": run.name,
        "form": meta["form"],
        "size": meta["size"],
        "task": meta["task"],
        "answers": answers,
        "answers_error": answers_error,
        "checks": checks,
        "n_correct": sum(bool(v) for v in applicable),
        "n_applicable": len(applicable),
        "all_correct": all(applicable),
    }


def main() -> None:
    batch, ref_dir = sys.argv[1], Path(sys.argv[2])
    out = forms.ROOT / "grades" / batch
    out.mkdir(parents=True, exist_ok=True)
    for path in out.glob("*.json"):
        path.unlink()
    for run in sorted((forms.ROOT / "runs" / batch).iterdir()):
        if (run / "meta.json").exists():
            result = grade(run, ref_dir)
            (out / f"{run.name}.json").write_text(
                json.dumps(result, indent=2) + "\n"
            )


if __name__ == "__main__":
    main()

"""Build one form of a multi-study research program, at a given size.

The program is a lab's series of cognitive training trials, one study per
cohort, each with its own data and scripts, pooled into one manuscript. The
studies share a scoring module and the protocol's settings, except where a
study copied them: studies 2, 5, 8, and 11 copied the scoring function, and
3, 7, and 11 the age range. After the manuscript was drafted, the shared
scoring was fixed (item 4 is reverse-scored, as the Methods always said),
committed, and never rerun, so every studies' outputs that use it are out of
date. The forms, which hold the same research:

- paper: the manuscript, its figures, and the data, without code
- repo: the same plus the code in Git, with the manuscript typed by hand
  and no single way to run everything
- make: the repo with a Makefile that runs everything, the manuscript
  written from a template
- calkit: the repo as a Calkit project, with a pipeline and a question per
  study whose answer is templated from its results

Usage: build_project.py <form> <n studies> <dest> [--calkit CMD]
    [--current] [--extend-study N]

--current reruns everything after the fix, and --extend-study adds years
of education to one study's model and reruns, for the reference answers.
"""

import argparse
import datetime
import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
FORMS = ["paper", "repo", "make", "calkit"]
TESTS = [
    "word recall",
    "digit span",
    "trail making",
    "verbal fluency",
    "pattern comparison",
    "story recall",
    "spatial span",
    "category switching",
    "picture naming",
    "symbol coding",
    "letter fluency",
    "object recall",
]
COHORTS = [
    "Riverside",
    "Oakfield",
    "Lakeview",
    "Hillcrest",
    "Maple Grove",
    "Stonebridge",
    "Fairhaven",
    "Brookside",
    "Cedar Point",
    "Westmoor",
    "Ashford",
    "Elmhurst",
]
BUILDER = ("Research Builder", "builder@example.org")
START = datetime.datetime(2026, 1, 5, 9, 0)
FIX_TIME = datetime.datetime(2026, 6, 15, 16, 30)
PACKAGES = [
    "matplotlib==3.11.2",
    "numpy==2.5.5",
    "pandas==3.1.1",
    "statsmodels==0.15.0",
]


def get_study(j: int) -> dict:
    """What sets study j apart from the others."""
    return {
        "j": j,
        "test": TESTS[j - 1],
        "cohort": COHORTS[j - 1],
        "local_scoring": j % 3 == 2,
        "local_ages": j % 4 == 3,
        # Assessors marked some visits invalid in the even studies, which
        # also adjust for sex
        "valid_flag": j % 2 == 0,
        "sex": j % 2 == 0,
        "n": 90 + 17 * j,
        "effect": 2.2 + 0.45 * ((j * 7) % 5),
    }


def get_target_study(n_studies: int) -> int:
    """The study tasks ask about: one that uses the shared code."""
    return max(1, n_studies // 2)


def get_truth_sets(n_studies: int) -> dict:
    """Which studies each shared file reaches, from how they're built."""
    studies = [get_study(j) for j in range(1, n_studies + 1)]
    return {
        "stale": [s["j"] for s in studies if not s["local_scoring"]],
        "age_range_affects": [s["j"] for s in studies if not s["local_ages"]],
        "deviations": [s["j"] for s in studies if s["local_scoring"]],
    }


def generate_data(study: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """A study's participants and visits, with items as recorded."""
    j = study["j"]
    rng = np.random.default_rng(1000 + j)
    n = study["n"]
    ids = [f"S{j}-{i:03d}" for i in range(1, n + 1)]
    age = rng.integers(57, 89, n)
    sex = rng.choice(["F", "M"], n)
    education = rng.integers(8, 21, n)
    arm = rng.permutation(np.array(["training", "control"] * n)[:n])
    participants = pd.DataFrame(
        {
            "participant_id": ids,
            "age": age,
            "sex": sex,
            "education_years": education,
            "arm": arm,
        }
    )
    ability = rng.normal(0, 1, n)
    t0 = 30 + 5 * ability - 0.15 * (age - 70) + 0.4 * (education - 14)
    t1 = (
        t0
        + study["effect"] * (arm == "training")
        + 0.5 * ability
        + 0.3 * (education - 14)
        + rng.normal(0, 3, n)
    )
    rows = []
    for i in range(n):
        for week, total in [(0, t0[i]), (12, t1[i])]:
            # Week 12 is missing for some participants
            if week == 12 and rng.random() < 0.07:
                continue
            values = np.clip(
                np.round(total / 6 + rng.normal(0, 1.2, 6)), 0, 10
            )
            # Items 2 and 4 are worded so a higher response is worse
            values[1] = 10 - values[1]
            values[3] = 10 - values[3]
            row = {"participant_id": ids[i], "week": week}
            row |= {f"item{k + 1}": int(v) for k, v in enumerate(values)}
            if study["valid_flag"]:
                row["valid"] = int(rng.random() > 0.04)
            rows.append(row)
    return participants, pd.DataFrame(rows)


SCORING = '''"""Scoring for the lab's six-item cognitive tests."""

ITEMS = [f"item{{i}}" for i in range(1, 7)]
# Items worded so a higher response means worse performance
REVERSED = {reversed}
MAX_RESPONSE = 10


def score(visits):
    """Total score per visit: the sum of six items, reversed items flipped."""
    items = visits[ITEMS].copy()
    for item in REVERSED:
        items[item] = MAX_RESPONSE - items[item]
    return items.sum(axis=1)
'''
CONFIG = '''"""Settings every study shares, from the program's protocol."""

MIN_AGE = 60
MAX_AGE = 85
FOLLOW_UP_WEEK = 12
'''


def get_scoring(fixed: bool) -> str:
    reversed_items = '["item2", "item4"]' if fixed else '["item2"]'
    return SCORING.format(reversed=reversed_items)


def get_prepare(study: dict) -> str:
    j = study["j"]
    lines = [
        f'"""Prepare Study {j}\'s analysis table ({study["test"]},'
        f' {study["cohort"]} cohort)."""',
        "",
        "import sys",
        "from pathlib import Path",
        "",
        "import pandas as pd",
        "",
        "ROOT = Path(__file__).resolve().parents[2]",
        "sys.path.insert(0, str(ROOT))",
    ]
    if study["local_ages"]:
        lines.append("from lib.config import FOLLOW_UP_WEEK  # noqa: E402")
    else:
        lines.append(
            "from lib.config import FOLLOW_UP_WEEK, MAX_AGE, MIN_AGE"
            "  # noqa: E402"
        )
    if not study["local_scoring"]:
        lines.append("from lib.scoring import score  # noqa: E402")
    lines += ["", f'RAW = ROOT / "data/raw/study{j}"']
    lines.append(f'OUT = ROOT / "results/study{j}"')
    if study["local_ages"]:
        lines += [
            f"# The {study['cohort']} ethics approval gives the ages itself",
            "MIN_AGE, MAX_AGE = 60, 85",
        ]
    if study["local_scoring"]:
        lines += [
            "# Copied from lib/scoring.py so this study's numbers stay put",
            "# while its abstract is under review",
            'ITEMS = [f"item{i}" for i in range(1, 7)]',
            'REVERSED = ["item2"]',
            "",
            "",
            "def score(visits):",
            "    items = visits[ITEMS].copy()",
            "    for item in REVERSED:",
            "        items[item] = 10 - items[item]",
            "    return items.sum(axis=1)",
            "",
        ]
    lines += [
        "",
        'participants = pd.read_csv(RAW / "participants.csv")',
        'visits = pd.read_csv(RAW / "visits.csv")',
    ]
    if study["valid_flag"]:
        lines += [
            "# Assessors flag visits they couldn't score reliably",
            "visits = visits[visits.valid == 1]",
        ]
    lines += [
        'visits["score"] = score(visits)',
        "baseline = visits[visits.week == 0][['participant_id', 'score']]",
        "follow_up = visits[visits.week == FOLLOW_UP_WEEK][",
        "    ['participant_id', 'score']",
        "]",
        "df = participants.merge(",
        "    baseline.rename(columns={'score': 'baseline'}), on='participant_id'",
        ").merge(",
        "    follow_up.rename(columns={'score': 'follow_up'}),",
        "    on='participant_id',",
        ")",
        "df = df[df.age.between(MIN_AGE, MAX_AGE)]",
        "OUT.mkdir(parents=True, exist_ok=True)",
        'df.to_csv(OUT / "analysis.csv", index=False)',
        f'print(f"Study {j}: {{len(df)}} participants")',
        "",
    ]
    return "\n".join(lines)


def get_fit(study: dict, education: bool = False) -> str:
    j = study["j"]
    terms = "training + baseline + age10"
    if study["sex"]:
        terms += " + C(sex)"
    if education:
        terms += " + education_years"
    return f'''"""Fit Study {j}'s primary model: ANCOVA of the week-12 score."""

import json
from pathlib import Path

import pandas as pd
import statsmodels.formula.api as smf

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "results/study{j}"

df = pd.read_csv(OUT / "analysis.csv")
df["training"] = (df.arm == "training").astype(int)
df["age10"] = df.age / 10
fit = smf.ols("follow_up ~ {terms}", data=df).fit()
low, high = fit.conf_int().loc["training"]
p = float(fit.pvalues["training"])
result = {{
    "n": int(fit.nobs),
    "effect": float(fit.params["training"]),
    "ci_low": float(low),
    "ci_high": float(high),
    "p": p,
    "p_text": "p < 0.001" if p < 0.001 else f"p = {{p:.3f}}",
}}
(OUT / "model.json").write_text(json.dumps(result, indent=2) + "\\n")
print(result)
'''


def get_figure(study: dict) -> str:
    j = study["j"]
    return f'''"""Plot Study {j}'s mean scores by arm and visit, with 95% CIs."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "results/study{j}"

df = pd.read_csv(OUT / "analysis.csv")
fig, ax = plt.subplots(figsize=(4, 3))
for arm, color in [("training", "#257de0"), ("control", "#f47230")]:
    sub = df[df.arm == arm]
    means = [sub.baseline.mean(), sub.follow_up.mean()]
    errs = [
        1.96 * sub.baseline.std() / len(sub) ** 0.5,
        1.96 * sub.follow_up.std() / len(sub) ** 0.5,
    ]
    ax.errorbar([0, 12], means, yerr=errs, label=arm, color=color, capsize=3)
ax.set_xlabel("Week")
ax.set_ylabel("{study["test"].capitalize()} score")
ax.set_title("Study {j}: {study["cohort"]}")
ax.legend()
fig.tight_layout()
fig.savefig(OUT / "figure.png", dpi=100, metadata={{"Software": None}})
'''


POOLED = '''"""Pool every study's training effect: fixed-effect inverse variance."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

paths = sorted(
    ROOT.glob("results/study*/model.json"),
    key=lambda p: int(p.parent.name.removeprefix("study")),
)
models = [json.loads(p.read_text()) for p in paths]
effects = np.array([m["effect"] for m in models])
se = np.array([(m["ci_high"] - m["ci_low"]) / (2 * 1.96) for m in models])
w = 1 / se**2
effect = float((w * effects).sum() / w.sum())
pooled_se = float(w.sum() ** -0.5)
q = float((w * (effects - effect) ** 2).sum())
i2 = max(0.0, (q - (len(models) - 1)) / q) if q > 0 else 0.0
result = {
    "k": len(models),
    "n": sum(m["n"] for m in models),
    "effect": effect,
    "ci_low": effect - 1.96 * pooled_se,
    "ci_high": effect + 1.96 * pooled_se,
    "i2": 100 * i2,
}
(ROOT / "results/pooled.json").write_text(json.dumps(result, indent=2) + "\\n")
fig, ax = plt.subplots(figsize=(5, 0.4 * len(models) + 1.5))
labels = [p.parent.name.replace("study", "Study ") for p in paths]
for i, m in enumerate(models):
    ax.plot([m["ci_low"], m["ci_high"]], [i, i], color="0.3")
    ax.plot(m["effect"], i, "s", color="#257de0")
ax.plot(
    [result["ci_low"], result["ci_high"]], [len(models)] * 2, color="black"
)
ax.plot(effect, len(models), "D", color="black")
ax.set_yticks(range(len(models) + 1), labels + ["Pooled"])
ax.axvline(0, color="0.7", lw=0.8)
ax.invert_yaxis()
ax.set_xlabel("Training effect (points)")
fig.tight_layout()
fig.savefig(ROOT / "results/forest.png", dpi=100, metadata={"Software": None})
print(result)
'''
WRITE_MANUSCRIPT = '''"""Write the manuscript from its template and the models' results."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

values = {
    p.parent.name: json.loads(p.read_text())
    for p in ROOT.glob("results/study*/model.json")
}
values["pooled"] = json.loads((ROOT / "results/pooled.json").read_text())
template = (ROOT / "manuscript/template.md").read_text()
(ROOT / "manuscript/manuscript.md").write_text(template.format_map(values))
'''


def get_manuscript_template(n_studies: int, figures: str) -> str:
    """The manuscript, with each number a placeholder for its result.

    figures is where the manuscript finds the figures, relative to it.
    """
    studies = [get_study(j) for j in range(1, n_studies + 1)]
    cohorts = ", ".join(s["cohort"] for s in studies)
    k = n_studies
    trials = "a randomized trial" if k == 1 else f"{k} randomized trials"
    lines = [
        "# Computerized cognitive training in older adults: a program of"
        f" {k} {'trial' if k == 1 else 'trials'}",
        "",
        "## Abstract",
        "",
        "Computerized cognitive training is widely offered to older adults,"
        " but its benefits vary between studies. We ran"
        f" {trials} of a 12-week training program in community cohorts"
        f" ({cohorts}), each with its own outcome test. Across"
        " {pooled[n]} participants, training raised week-12 test scores by"
        " {pooled[effect]:.2f} points (95% CI {pooled[ci_low]:.2f} to"
        " {pooled[ci_high]:.2f}) on a 0–60 scale.",
        "",
        "## Methods",
        "",
        "### Common protocol",
        "",
        "Each study recruited adults from one community cohort and"
        " randomized them to 12 weeks of computerized training or a"
        " waitlist control. Participants aged 60 to 85 at enrollment with"
        " a scored baseline and week-12 assessment were analyzed. Each"
        " study's outcome is a six-item test, each item scored 0 to 10;"
        " items 2 and 4 are worded so that a higher response is worse and"
        " are reverse-scored (10 minus the response), and the total score"
        " is the sum of the six items (0–60). The primary model in each"
        " study is an ANCOVA: ordinary least squares regression of the"
        " week-12 score on arm (training vs. control), baseline score, and"
        " age per 10 years, with further covariates where a study's"
        " Methods say so. Effects are pooled across studies by"
        " fixed-effect inverse-variance weighting.",
        "",
    ]
    for s in studies:
        j = s["j"]
        key = f"study{j}"
        lines += [
            f"## Study {j}: {s['test']} in the {s['cohort']} cohort",
            "",
            "### Methods",
            "",
        ]
        methods = (
            f"Study {j} enrolled {s['n']} adults from the {s['cohort']}"
            f" cohort, with {s['test']} as its outcome."
        )
        if s["valid_flag"]:
            methods += (
                " Visits the assessor flagged as not reliably scored were"
                " excluded."
            )
        if s["sex"]:
            methods += " The primary model also adjusts for sex."
        lines += [methods, "", "### Results", ""]
        lines += [
            f"The analysis included {{{key}[n]}} participants. Training"
            f" raised week-12 {s['test']} scores by {{{key}[effect]:.2f}}"
            f" points (95% CI {{{key}[ci_low]:.2f}} to"
            f" {{{key}[ci_high]:.2f}}; {{{key}[p_text]}}; Figure {j}).",
            "",
            f"![Figure {j}: mean {s['test']} score by arm at baseline and"
            f" week 12, with 95% CIs]({figures}/study{j}/figure.png)",
            "",
        ]
    lines += [
        "## Pooled analysis",
        "",
        f"Pooling the {k} {'study' if k == 1 else 'studies'}, training"
        " raised week-12 scores by {pooled[effect]:.2f} points (95% CI"
        " {pooled[ci_low]:.2f} to {pooled[ci_high]:.2f}; N = {pooled[n]};"
        f" I² = {{pooled[i2]:.0f}}%; Table 1, Figure {k + 1}).",
        "",
        "Table 1: training effect by study.",
        "",
        "| Study | Outcome | Cohort | N | Effect (95% CI) |",
        "| --- | --- | --- | ---: | --- |",
    ]
    for s in studies:
        key = f"study{s['j']}"
        lines.append(
            f"| {s['j']} | {s['test']} | {s['cohort']} | {{{key}[n]}} |"
            f" {{{key}[effect]:.2f}} ({{{key}[ci_low]:.2f}} to"
            f" {{{key}[ci_high]:.2f}}) |"
        )
    lines += [
        "| Pooled | | | {pooled[n]} | {pooled[effect]:.2f}"
        " ({pooled[ci_low]:.2f} to {pooled[ci_high]:.2f}) |",
        "",
        f"![Figure {k + 1}: training effect by study and pooled, with 95%"
        f" CIs]({figures}/forest.png)",
        "",
        "## Discussion",
        "",
        "Training improved scores in every cohort, by amounts that differed"
        " between tests. The program's pooled estimate is a modest benefit"
        " at 12 weeks; whether it lasts is the subject of the follow-up"
        " studies now under way.",
        "",
    ]
    return "\n".join(lines)


DATA_README = """# Data

Each study's raw exports are in `raw/study<N>/`:

- `participants.csv`: one row per enrolled participant: `participant_id`,
  `age` (years at enrollment), `sex` (F or M), `education_years`, and
  `arm` (training or control)
- `visits.csv`: one row per assessment: `participant_id`, `week` (0 or 12),
  and the six item responses `item1` to `item6` (0 to 10, as recorded,
  before any reverse scoring); the even-numbered studies also have
  `valid` (1, or 0 for a visit the assessor flagged as not reliably
  scored)
"""
READMES = {
    "paper": """# Cognitive training program

The manuscript (`manuscript.md`, with its figures in `figures/`) and the
data it analyzes (`data/`). The analysis code isn't shared.
""",
    "repo": """# Cognitive training program

Analysis for the lab's cognitive training trials, one study per cohort.

- `data/raw/study<N>/`: each study's exports (see `data/README.md`)
- `lib/`: scoring and protocol settings the studies share
- `studies/study<N>/`: each study's scripts; run `prepare.py`, then
  `fit.py` and `figure.py`, from this folder, e.g.,
  `python studies/study1/prepare.py`
- `pooled/pooled.py`: pools the studies' effects into `results/pooled.json`
  and the forest plot
- `manuscript/manuscript.md`: the manuscript
""",
    "make": """# Cognitive training program

Analysis for the lab's cognitive training trials, one study per cohort.
Run `make` to rebuild everything, from each study's analysis table to
the manuscript (`manuscript/manuscript.md`, written from
`manuscript/template.md` with the results).

- `data/raw/study<N>/`: each study's exports (see `data/README.md`)
- `lib/`: scoring and protocol settings the studies share
- `studies/study<N>/`: each study's scripts
- `pooled/pooled.py`: pools the studies' effects
""",
    "calkit": """# Cognitive training program

Analysis for the lab's cognitive training trials, one study per cohort, as
a Calkit project. Run `calkit run` to rebuild everything, from each study's
analysis table to the manuscript (`manuscript/manuscript.md`, written from
`manuscript/template.md` with the results). Each study's question and its
answer are in `calkit.yaml`.

- `data/raw/study<N>/`: each study's exports (see `data/README.md`)
- `lib/`: scoring and protocol settings the studies share
- `studies/study<N>/`: each study's scripts
- `pooled/pooled.py`: pools the studies' effects
""",
}


def get_inputs(study: dict) -> list[str]:
    """What a study's prepare step reads, besides its script."""
    j = study["j"]
    inputs = [f"data/raw/study{j}/participants.csv"]
    inputs.append(f"data/raw/study{j}/visits.csv")
    inputs.append("lib/config.py")
    if not study["local_scoring"]:
        inputs.append("lib/scoring.py")
    return inputs


def get_makefile(n_studies: int) -> str:
    studies = [get_study(j) for j in range(1, n_studies + 1)]
    models = " ".join(f"results/study{s['j']}/model.json" for s in studies)
    figures = " ".join(f"results/study{s['j']}/figure.png" for s in studies)
    lines = [
        "PYTHON ?= python",
        "",
        "all: manuscript/manuscript.md",
        "",
        "manuscript/manuscript.md: scripts/write_manuscript.py"
        " manuscript/template.md results/pooled.json"
        f" {models} {figures}",
        "\t$(PYTHON) scripts/write_manuscript.py",
        "",
        f"results/pooled.json results/forest.png &: pooled/pooled.py {models}",
        "\t$(PYTHON) pooled/pooled.py",
        "",
    ]
    for s in studies:
        j = s["j"]
        d = f"studies/study{j}"
        r = f"results/study{j}"
        lines += [
            f"{r}/analysis.csv: {d}/prepare.py {' '.join(get_inputs(s))}",
            f"\t$(PYTHON) {d}/prepare.py",
            "",
            f"{r}/model.json: {d}/fit.py {r}/analysis.csv",
            f"\t$(PYTHON) {d}/fit.py",
            "",
            f"{r}/figure.png: {d}/figure.py {r}/analysis.csv",
            f"\t$(PYTHON) {d}/figure.py",
            "",
        ]
    lines += [".PHONY: all", ""]
    return "\n".join(lines)


def get_calkit_config(n_studies: int, questions: bool) -> dict:
    studies = [get_study(j) for j in range(1, n_studies + 1)]
    stages: dict = {}

    def add(
        name: str, script: str, inputs: list[str], outputs: list[str]
    ) -> None:
        stages[name] = {
            "kind": "python-script",
            "environment": "main",
            "script_path": script,
            "inputs": inputs,
            "outputs": [{"path": o, "storage": "git"} for o in outputs],
        }

    for s in studies:
        j = s["j"]
        d = f"studies/study{j}"
        r = f"results/study{j}"
        add(f"prepare-study{j}", f"{d}/prepare.py", get_inputs(s), [])
        stages[f"prepare-study{j}"]["outputs"] = [
            {"path": f"{r}/analysis.csv", "storage": "git"}
        ]
        add(
            f"fit-study{j}",
            f"{d}/fit.py",
            [f"{r}/analysis.csv"],
            [f"{r}/model.json"],
        )
        add(
            f"figure-study{j}",
            f"{d}/figure.py",
            [f"{r}/analysis.csv"],
            [f"{r}/figure.png"],
        )
    # The manuscript, and its questions, come once every study is in
    if questions:
        add(
            "pool",
            "pooled/pooled.py",
            [f"results/study{s['j']}/model.json" for s in studies],
            ["results/pooled.json", "results/forest.png"],
        )
        add(
            "write-manuscript",
            "scripts/write_manuscript.py",
            [
                "manuscript/template.md",
                "results/pooled.json",
                *[f"results/study{s['j']}/model.json" for s in studies],
                *[f"results/study{s['j']}/figure.png" for s in studies],
            ],
            ["manuscript/manuscript.md"],
        )
    config: dict = {
        "environments": {"main": {"kind": "uv", "path": "pyproject.toml"}},
        "pipeline": {"stages": stages},
    }
    if not questions:
        return config
    doc = {"kind": "document", "path": "manuscript/manuscript.md"}
    qs = []
    for s in studies:
        j = s["j"]
        model = f"results/study{j}/model.json"
        qs.append(
            {
                "question": f"Does training improve {s['test']} scores in"
                f" the {s['cohort']} cohort (Study {j})?",
                "hypothesis": "Training raises week-12 scores relative to"
                " waitlist control.",
                "approach": "ANCOVA of the week-12 score on arm, baseline"
                " score, and age per 10 years"
                + (", and sex" if s["sex"] else "")
                + ", in participants aged 60 to 85 with both visits scored"
                + (" and not flagged invalid" if s["valid_flag"] else "")
                + "; scores sum six items with items 2 and 4"
                " reverse-scored.",
                "answer": "Yes. Training raised week-12 scores by"
                " {effect:.2f} points (95% CI {low:.2f} to {high:.2f};"
                " N = {n}).",
                "evidence": [
                    {
                        "kind": "result",
                        "path": model,
                        "values": {
                            "effect": "effect",
                            "low": "ci_low",
                            "high": "ci_high",
                            "n": "n",
                        },
                    },
                    {
                        "kind": "figure",
                        "path": f"results/study{j}/figure.png",
                    },
                    doc | {"section": f"Study {j}"},
                ],
            }
        )
    qs.append(
        {
            "question": "Across the program, how much does training raise"
            " scores?",
            "hypothesis": "Pooled, training raises week-12 scores.",
            "approach": "Fixed-effect inverse-variance pooling of every"
            " study's ANCOVA estimate.",
            "answer": "Pooling {k} studies (N = {n}), training raised"
            " week-12 scores by {effect:.2f} points (95% CI {low:.2f} to"
            " {high:.2f}; I² = {i2:.0f}%).",
            "evidence": [
                {
                    "kind": "result",
                    "path": "results/pooled.json",
                    "values": {
                        "k": "k",
                        "n": "n",
                        "effect": "effect",
                        "low": "ci_low",
                        "high": "ci_high",
                        "i2": "i2",
                    },
                },
                {"kind": "figure", "path": "results/forest.png"},
                doc | {"section": "Pooled analysis"},
            ],
        }
    )
    config["questions"] = qs
    return config


class Builder:
    def __init__(self, form: str, n_studies: int, dest: Path, calkit: str):
        self.form = form
        self.n = n_studies
        self.dest = dest
        self.calkit = shlex.split(calkit)
        self.when = START
        self.git = form != "paper"
        self.last = 0.0
        self.py = sys.executable
        self.env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"VIRTUAL_ENV", "PYTHONPATH", "CONDA_PREFIX"}
        }
        self.env |= {
            "GIT_AUTHOR_NAME": BUILDER[0],
            "GIT_AUTHOR_EMAIL": BUILDER[1],
            "GIT_COMMITTER_NAME": BUILDER[0],
            "GIT_COMMITTER_EMAIL": BUILDER[1],
            "MPLBACKEND": "Agg",
            "TZ": "America/Los_Angeles",
        }

    def run(self, cmd: list[str]) -> str:
        env = self.env | {
            "GIT_AUTHOR_DATE": self.when.isoformat(),
            "GIT_COMMITTER_DATE": self.when.isoformat(),
        }
        p = subprocess.run(
            cmd, cwd=self.dest, env=env, capture_output=True, text=True
        )
        if p.returncode != 0:
            raise RuntimeError(f"{cmd} failed:\n{p.stdout}\n{p.stderr}")
        return p.stdout

    def write(self, rel: str, text: str) -> None:
        path = self.dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def stamp(self, rels: list[str] | None = None) -> None:
        """Give files changed since the last step this step's time."""
        t = self.when.timestamp()
        for path in self.dest.rglob("*"):
            parts = path.relative_to(self.dest).parts
            if {".git", ".venv", ".dvc"} & set(
                parts
            ) or "__pycache__" in parts:
                continue
            rel = str(path.relative_to(self.dest))
            if (
                path.is_file()
                and (rels is None or rel in rels)
                and path.stat().st_mtime > self.last
            ):
                os.utime(path, (t, t))
        self.last = datetime.datetime.now().timestamp()

    def commit(self, message: str) -> None:
        if self.git:
            self.run(["git", "add", "-A"])
            self.run(["git", "commit", "-q", "-m", message])

    def run_study(self, j: int) -> None:
        for script in ["prepare", "fit", "figure"]:
            self.run([self.py, f"studies/study{j}/{script}.py"])

    def run_all(self) -> None:
        """Run everything, as each form's researcher does."""
        if self.form == "calkit":
            self.run([*self.calkit, "run"])
        elif self.form == "make":
            self.run(["make", "-s", f"PYTHON={self.py}"])
        else:
            for j in range(1, self.n + 1):
                self.run_study(j)
            self.run([self.py, "pooled/pooled.py"])

    def write_typed_manuscript(self, path: str, figures: str) -> None:
        """The manuscript as its author typed it from the results."""
        values = {
            f"study{j}": json.loads(
                (self.dest / f"results/study{j}/model.json").read_text()
            )
            for j in range(1, self.n + 1)
        }
        values["pooled"] = json.loads(
            (self.dest / "results/pooled.json").read_text()
        )
        template = get_manuscript_template(self.n, figures)
        self.write(path, template.format_map(values))

    def step(
        self, when: datetime.datetime, fn: Callable[..., None], *args: int
    ) -> None:
        self.when = when
        fn(*args)
        self.stamp()

    def build(self, current: bool, extend_study: int | None) -> None:
        if self.dest.exists():
            shutil.rmtree(self.dest)
        self.dest.mkdir(parents=True)
        self.last = 0.0
        work = self.dest
        if self.form == "paper":
            # The paper's results come from the repo form's code, which
            # isn't shared; build it alongside and keep what's published
            self.dest = work.parent / f".{work.name}-code"
            if self.dest.exists():
                shutil.rmtree(self.dest)
            self.dest.mkdir(parents=True)
        code_form = "repo" if self.form == "paper" else self.form
        calkit = code_form == "calkit"

        def start() -> None:
            if self.git:
                self.run(["git", "init", "-q", "-b", "main"])
            if calkit:
                self.run([*self.calkit, "init"])
                shutil.copy(HERE / "uv.lock", self.dest / "uv.lock")
                self.write(
                    "pyproject.toml",
                    (HERE / "pyproject.toml").read_text(),
                )
                self.write(".python-version", "3.12\n")
            self.write("lib/__init__.py", "")
            self.write("lib/config.py", CONFIG)
            self.write("lib/scoring.py", get_scoring(fixed=False))
            self.write("data/README.md", DATA_README)
            self.write(".gitignore", "__pycache__/\n.venv/\n")
            self.commit("Add shared scoring and protocol settings")

        def add_study(j: int) -> None:
            s = get_study(j)
            participants, visits = generate_data(s)
            raw = f"data/raw/study{j}"
            (self.dest / raw).mkdir(parents=True, exist_ok=True)
            participants.to_csv(
                self.dest / raw / "participants.csv", index=False
            )
            visits.to_csv(self.dest / raw / "visits.csv", index=False)
            d = f"studies/study{j}"
            self.write(f"{d}/prepare.py", get_prepare(s))
            self.write(f"{d}/fit.py", get_fit(s))
            self.write(f"{d}/figure.py", get_figure(s))
            if calkit:
                self.write_calkit(j, questions=False)
                self.run([*self.calkit, "run"])
            elif code_form == "make":
                self.write("Makefile", get_makefile(j))
                r = f"results/study{j}"
                self.run(
                    [
                        "make",
                        "-s",
                        f"PYTHON={self.py}",
                        f"{r}/model.json",
                        f"{r}/figure.png",
                    ]
                )
            else:
                self.run_study(j)
            self.commit(f"Add Study {j} ({s['test']}, {s['cohort']} cohort)")

        def draft() -> None:
            self.write("pooled/pooled.py", POOLED)
            self.write("README.md", READMES[code_form])
            if code_form == "repo":
                self.run([self.py, "pooled/pooled.py"])
                self.write_typed_manuscript(
                    "manuscript/manuscript.md", "../results"
                )
            else:
                self.write("scripts/write_manuscript.py", WRITE_MANUSCRIPT)
                self.write(
                    "manuscript/template.md",
                    get_manuscript_template(self.n, "../results"),
                )
                if calkit:
                    self.write_calkit(self.n, questions=True)
                    self.run([*self.calkit, "run"])
                    self.run([*self.calkit, "check", "questions"])
                else:
                    self.write("Makefile", get_makefile(self.n))
                    self.run(["make", "-s", f"PYTHON={self.py}"])
            self.commit("Draft manuscript")

        def fix() -> None:
            self.write("lib/scoring.py", get_scoring(fixed=True))
            self.commit("Fix reverse scoring of item 4")

        def rerun() -> None:
            if code_form == "repo":
                self.run_all()
                self.write_typed_manuscript(
                    "manuscript/manuscript.md", "../results"
                )
            else:
                self.run_all()
            self.commit("Rerun after scoring fix")

        def extend(j: int) -> None:
            self.write(f"studies/study{j}/fit.py", get_fit(get_study(j), True))
            rerun()

        self.step(START, start)
        for j in range(1, self.n + 1):
            self.step(
                START + datetime.timedelta(days=14 * (j - 1)), add_study, j
            )
        self.step(START + datetime.timedelta(days=14 * self.n + 7), draft)
        self.step(FIX_TIME, fix)
        if current or extend_study:
            self.step(FIX_TIME + datetime.timedelta(days=1), rerun)
        if extend_study:
            self.step(
                FIX_TIME + datetime.timedelta(days=2), extend, extend_study
            )
        for p in self.dest.rglob("__pycache__"):
            shutil.rmtree(p)
        if self.form == "paper":
            self.publish_paper(work)

    def write_calkit(self, n: int, questions: bool) -> None:
        from ruamel.yaml import YAML

        yaml = YAML()
        yaml.width = 100
        path = self.dest / "calkit.yaml"
        existing: dict = {}
        if path.exists():
            existing = yaml.load(path) or {}
        config = dict(existing) | get_calkit_config(n, questions)
        with open(path, "w") as f:
            yaml.dump(config, f)

    def publish_paper(self, work: Path) -> None:
        """The paper form: what the code built, minus the code."""
        code = self.dest
        self.dest = work
        values = {
            f"study{j}": json.loads(
                (code / f"results/study{j}/model.json").read_text()
            )
            for j in range(1, self.n + 1)
        }
        values["pooled"] = json.loads(
            (code / "results/pooled.json").read_text()
        )
        self.write(
            "manuscript.md",
            get_manuscript_template(self.n, "figures").format_map(values),
        )
        for j in range(1, self.n + 1):
            src = code / f"results/study{j}/figure.png"
            dest = work / f"figures/study{j}/figure.png"
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        shutil.copy2(code / "results/forest.png", work / "figures/forest.png")
        shutil.copytree(code / "data", work / "data")
        self.write("README.md", READMES["paper"])
        shutil.rmtree(code)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("form", choices=FORMS)
    parser.add_argument("n_studies", type=int)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--calkit", default="calkit")
    parser.add_argument("--current", action="store_true")
    parser.add_argument("--extend-study", type=int)
    args = parser.parse_args()
    Builder(args.form, args.n_studies, args.dest.resolve(), args.calkit).build(
        args.current, args.extend_study
    )
    print(args.dest)


if __name__ == "__main__":
    main()

"""Tests for ``calkit.reproducibility``."""

import json
import os
import subprocess

import calkit
from calkit.dvc import run_dvc_command
from calkit.reproducibility import (
    ReproCheck,
    check_document_values,
    check_reproducibility,
    find_document_numbers,
    find_literals_in_project,
    find_retyped_values,
    find_scripts_not_in_pipeline,
    find_typed_numbers,
    find_unattributed_markdown_numbers,
    find_unattributed_numbers,
    fix_document_values,
)

# Cases the browser extension's finder of typed numbers is tested against too
TYPED_NUMBERS_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "test", "typed-numbers.json"
)


def test_check_reproducibility(tmp_dir):
    res = check_reproducibility()
    assert not res.is_git_repo
    subprocess.run(["git", "init"])
    res = check_reproducibility()
    assert res.is_git_repo
    assert not res.is_dvc_repo
    assert not res.has_readme
    assert "no README.md" in res.recommendation  # type: ignore
    run_dvc_command(["init"])
    res = check_reproducibility()
    assert res.is_dvc_repo
    assert res.n_dvc_remotes == 0
    assert not res.has_calkit_info
    assert not res.has_dev_container
    assert not res.has_pipeline
    print(res.to_pretty())
    with open("README.md", "w") as f:
        f.write("Simply execute `calkit run` to reproduce.")
    res = check_reproducibility()
    assert res.has_readme
    assert res.instructions_in_readme
    # Attribution counts as provenance alongside a stage or an import, for
    # datasets, figures, publications, and misc alike; an entry with none
    # of them is what gets flagged
    ck_info: dict = {
        "datasets": [
            {"path": "raw.csv", "created_by": {"email": "me@x.edu"}},
            {"path": "pub.csv", "imported_from": {"doi": "10.1234/x"}},
            {"path": "out.csv", "stage": "make"},
            {"path": "mystery.csv"},
        ],
        "figures": [
            {"path": "schematic.svg", "created_by": {"email": "me@x.edu"}},
            {"path": "mystery.png"},
            # Exported, so a person can't be its origin
            {"path": "exported.png", "created_by": {"email": "me@x.edu"}},
        ],
        "publications": [
            {"path": "paper.pdf", "imported_from": {"doi": "10.1234/y"}}
        ],
        "misc": [
            {"path": "rig.jpg", "created_by": {"email": "me@x.edu"}},
            {"path": "solver.toml", "imported_from": {"url": "https://x"}},
            {"path": "mystery.bin"},
        ],
        "tables": [
            {"path": "results.csv", "stage": "summarize"},
            {"path": "mystery.csv"},
        ],
        "presentations": [
            {"path": "talk.pdf", "stage": "build-talk"},
        ],
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    res = check_reproducibility()
    assert res.n_datasets == 4
    assert res.n_datasets_no_import_or_stage == 1
    assert res.n_datasets_with_import_or_stage == 3
    assert res.n_figures == 3
    assert res.n_figures_no_import_or_stage == 2
    assert res.n_publications_no_import_or_stage == 0
    assert res.n_misc == 3
    assert res.n_misc_no_import_or_stage == 1
    assert res.n_misc_with_import_or_stage == 2
    assert res.n_tables == 2
    assert res.n_tables_no_import_or_stage == 1
    assert res.n_tables_with_import_or_stage == 1
    assert res.n_presentations == 1
    assert res.n_presentations_no_import_or_stage == 0
    assert res.n_presentations_with_import_or_stage == 1
    assert "Misc with provenance recorded" in res.to_pretty()
    assert "Tables with provenance recorded" in res.to_pretty()
    # What's shown is followed back to its sources: a figure or table with
    # nothing behind it is a gap, while one whose stage isn't compiled yet
    # is taken at its word
    assert res.provenance_gaps == [
        "origin not defined for mystery.png",
        "origin not defined for exported.png",
        "origin not defined for mystery.csv",
    ]
    assert "with origin not defined: 3" in res.to_pretty()
    # Nothing tracked yet, so no scripts to flag, and the mystery misc
    # artifact isn't of a kind that's hard to make by hand
    assert res.scripts_not_in_pipeline == []
    assert res.misc_needing_provenance == []
    # A PNG or a docx with nothing recorded is flagged on its own: nobody
    # makes one by hand, so there's a stage, an export, or a person to name
    ck_info["misc"] += [
        {"path": "plot.png"},
        {"path": "notes.md"},
        {"path": "report.docx", "created_by": {"email": "me@x.edu"}},
        {"path": "slides.PPTX"},
    ]
    # Scripts are the tracked ones no stage names, in either pipeline;
    # tooling and environment directories don't count, nor do untracked
    # files, and a nested project's files are relative to it. A folder a
    # stage reads or writes covers the scripts in it, e.g., a package's
    # modules or data written as Python
    ck_info["environments"] = {
        "py": {"kind": "venv", "path": "requirements.txt", "prefix": "myenv"}
    }
    ck_info["pipeline"] = {
        "stages": {
            "nb": {
                "kind": "jupyter-notebook",
                "notebook_path": "analysis.ipynb",
                "environment": "py",
                "inputs": ["src/pkg"],
                "outputs": ["data"],
            }
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("dvc.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "stages": {
                    "plot": {
                        "cmd": "calkit xenv -n py -- python scripts/plot.py",
                        "deps": ["./scripts/load.py"],
                    }
                }
            },
            f,
        )
    for path in [
        "scripts/plot.py",
        "scripts/load.py",
        "scripts/orphan.py",
        "analysis.ipynb",
        "explore.R",
        "renv/activate.R",
        ".devcontainer/setup.sh",
        "myenv/hook.sh",
        "requirements.txt",
        "untracked.py",
        "src/pkg/mod.py",
        "data/params.py",
    ]:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write("")
    subprocess.check_call(
        [
            "git",
            "add",
            "--",
            "scripts",
            "analysis.ipynb",
            "explore.R",
            "renv",
            ".devcontainer",
            "myenv",
            "requirements.txt",
            "src",
            "data",
        ]
    )
    res = check_reproducibility()
    assert res.misc_needing_provenance == ["plot.png", "slides.PPTX"]
    assert res.n_misc_needing_provenance == 2
    assert res.n_misc_no_import_or_stage == 4
    assert res.scripts_not_in_pipeline == ["explore.R", "scripts/orphan.py"]
    assert res.n_scripts_not_in_pipeline == 2
    assert "Scripts not run by any pipeline stage: 2" in res.to_pretty()
    # A folder that's only named, e.g., like the environment, isn't read or
    # written, so it doesn't cover what's in it
    os.makedirs("py")
    with open("py/tool.py", "w") as f:
        f.write("")
    subprocess.check_call(["git", "add", "py/tool.py"])
    assert "py/tool.py" in find_scripts_not_in_pipeline()
    subprocess.check_call(["git", "rm", "-q", "--cached", "py/tool.py"])
    assert "lacking provenance: 2" in res.to_pretty()
    # Both make it into the recommendation once the basics are in place,
    # scripts first, since an unrun script is a gap in the pipeline itself
    good = res.model_dump(exclude={"recommendation"}) | {
        "n_dvc_remotes": 1,
        "has_pipeline": True,
        "stages_without_env": [],
    }
    rec = ReproCheck.model_validate(good).recommendation
    assert "2 scripts (explore.R, scripts/orphan.py)" in rec  # type: ignore
    rec = ReproCheck.model_validate(
        good | {"scripts_not_in_pipeline": []}
    ).recommendation
    assert "2 misc artifacts (plot.png, slides.PPTX)" in rec  # type: ignore
    good |= {"scripts_not_in_pipeline": [], "misc_needing_provenance": []}
    rec = ReproCheck.model_validate(good).recommendation
    assert "e.g., origin not defined for mystery.png" in rec  # type: ignore
    rec = ReproCheck.model_validate(
        good | {"provenance_gaps": []}
    ).recommendation
    assert "datasets with no provenance" in rec  # type: ignore
    # What a LaTeX document shows is followed too, whether cited with
    # \\ckfigure or included plainly, and a plain include is fine wherever
    # the pipeline made the file, e.g., copied in by a map-paths stage or
    # written by a json-to-latex one
    ck_info["pipeline"]["stages"]["paper"] = {
        "kind": "latex",
        "target_path": "paper/main.tex",
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("dvc.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "stages": {
                    "plot": {
                        "cmd": "calkit xenv -n py -- python scripts/plot.py",
                        "deps": ["scripts/plot.py"],
                        "outs": ["figures/fit.png", "results/fit.json"],
                    },
                    "copy-figs": {
                        "cmd": "calkit map-paths",
                        "deps": ["figures/fit.png"],
                        "outs": ["paper/figs/fit.png"],
                    },
                    "table": {
                        "cmd": "calkit latex from-json results/fit.json",
                        "deps": ["results/fit.json"],
                        "outs": ["paper/table.tex"],
                    },
                }
            },
            f,
        )
    os.makedirs("paper/figs")
    for path in ["paper/figs/fit.png", "paper/table.tex", "paper/drawn.png"]:
        with open(path, "w") as f:
            f.write("")
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\usepackage{calkit}\n"
            "\\begin{document}\n"
            "\\includegraphics{figs/fit}\n\\input{table}\n"
            "\\includegraphics[width=1cm]{drawn.png}\n"
            "\\ckfigure{figures/pasted.png}\n"
            "\\end{document}\n"
        )
    res = check_reproducibility()
    expected = [
        "origin not defined for figures/pasted.png",
        "origin not defined for paper/drawn.png",
    ]
    assert [
        g
        for g in res.provenance_gaps
        if "mystery" not in g and "exported" not in g
    ] == expected
    # The same paper, named relative to its stage's working directory
    ck_info["pipeline"]["stages"]["paper"] = {
        "kind": "latex",
        "wdir": "paper",
        "target_path": "main.tex",
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    res = check_reproducibility()
    assert [
        g
        for g in res.provenance_gaps
        if "mystery" not in g and "exported" not in g
    ] == expected
    # Files outside the project that pipeline scripts and notebooks read or
    # write only exist on one machine, which is found from anywhere, e.g.,
    # by the hub, which doesn't run from the project
    assert res.paths_outside_project == []
    assert "outside the project used by pipeline scripts: 0" in (
        res.to_pretty()
    )
    ck_info["pipeline"]["stages"]["fit"] = {
        "kind": "python-script",
        "script_path": "scripts/fit.py",
        "environment": "py",
    }
    # One named relative to its working directory is found there
    ck_info["pipeline"]["stages"]["wake"] = {
        "kind": "python-script",
        "wdir": "analysis",
        "script_path": "wake.py",
        "environment": "py",
    }
    os.makedirs("analysis", exist_ok=True)
    with open("analysis/wake.py", "w") as f:
        f.write('open("/Users/me/Box/wake.csv")\n')
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("scripts/fit.py", "w") as f:
        f.write(
            "import pandas as pd\n"
            'df = pd.read_csv("/Users/me/Box/runs.csv")\n'
            'df.to_csv("data/fit.csv")\n'
            'df.to_csv("../shared/fit.csv")\n'
        )
    with open("analysis.ipynb", "w") as f:
        json.dump(
            {
                "cells": [
                    {
                        "cell_type": "code",
                        "source": ['open("~/Desktop/notes.txt")'],
                    }
                ],
                "metadata": {},
            },
            f,
        )
    wdir = os.getcwd()
    os.chdir("paper")
    try:
        res = check_reproducibility(wdir=wdir)
    finally:
        os.chdir(wdir)
    assert sorted(res.paths_outside_project) == [
        "analysis.ipynb reads ~/Desktop/notes.txt",
        "analysis/wake.py reads /Users/me/Box/wake.csv",
        "scripts/fit.py reads /Users/me/Box/runs.csv",
        "scripts/fit.py writes ../shared/fit.csv",
    ]
    assert "outside the project used by pipeline scripts: 4" in (
        res.to_pretty()
    )
    assert "outside" in res.categories_with_detail
    rec = ReproCheck.model_validate(
        good | {"paths_outside_project": res.paths_outside_project}
    ).recommendation
    assert "4 files outside the project" in rec  # type: ignore


def test_check_call():
    out = (
        subprocess.check_output(
            ["calkit", "check", "call", "echo sup", "--if-error", "echo yo"]
        )
        .decode()
        .strip()
        .split("\n")
    )
    out = [v.strip() for v in out]
    assert "sup" in out
    assert "yo" not in out
    out = (
        subprocess.check_output(
            ["calkit", "check", "call", "sup", "--if-error", "echo yo"]
        )
        .decode()
        .strip()
        .split("\n")
    )
    out = [v.strip() for v in out]
    assert "yo" in out


def test_find_retyped_values(tmp_dir):
    def values(tex, project_values=None):
        return [
            (f["value"], f["line"], f["column"])
            for f in find_retyped_values(
                find_typed_numbers(tex, "main.tex", main=False), project_values
            )
        ]

    project = {"0.42": "results.json:Cd", "1.25e-05": "results.json:Nu"}
    # The problem worth solving: a value the pipeline produces, typed into
    # the prose, correct today and wrong the next time the stage runs
    assert values("The drag coefficient is 0.42.", project) == [
        ("0.42", 1, 25)
    ]
    assert values("$\\nu = 1.25e-05$", project) == [("1.25e-05", 1, 8)]
    # Every occurrence, since each one goes stale separately
    assert len(values("0.42 and again 0.42", project)) == 2
    # A number the project does not produce is not the paper's problem: a
    # quantity quoted from a reference, chosen by the author, or written
    # as prose has nothing to be traced to
    assert values("Others report 4.75 at that Reynolds number.", project) == []
    assert values("a coefficient of order 0.03", project) == []
    # Not a substring of a longer number
    assert values("10.425 and 0.4251", project) == []
    # Somewhere a number can appear without being a result: a citation, a
    # link, a label, and the options of a figure macro, Calkit's included
    widths = {"0.55": "results.json:Width"}
    assert values(r"\\ckfigure[width=0.55\\textwidth]{../f.pdf}", widths) == []
    assert (
        values(r"\\includegraphics[width=0.55\\textwidth]{f.pdf}", widths)
        == []
    )
    assert values(r"\\cite{smith0.42}", project) == []
    assert values(r"\\href{https://x.org/0.42}{link}", project) == []
    assert values("% a comment with 0.42", project) == []
    # Or on a line marked as not results, whatever else its comment says
    assert values("Cd is 0.42. % calkit: ignore, a coincidence", project) == []
    assert values("Cd is 0.42. \\% calkit: ignore", project) != []
    assert values(r"\\setlength{\\parindent}{0.55in}", widths) == []
    # A value has to be distinctive before its appearance means anything:
    # a small integer or a one-digit decimal turns up in every paper
    assert values("we ran 3 cases", {"3": "results.json:NCases"}) == []
    assert values("about 0.5 of them", {"0.5": "results.json:Frac"}) == []
    assert values("a value of 0.50", {"0.50": "results.json:Frac"}) == [
        ("0.50", 1, 12)
    ]
    # A larger integer is distinctive: a bare 500 in prose is very likely
    # the 500 the config names, where a bare 8 is not
    assert values("500 random restarts", {"500": "results.json:NRandom"}) == [
        ("500", 1, 1)
    ]
    assert values("we used 99 seeds", {"99": "results.json:NSeeds"}) == []
    # Nothing to compare against means nothing to say
    assert values("The drag coefficient is 0.42.") == []
    # A finding names where the value came from, so the fix is obvious
    findings = find_retyped_values(
        find_typed_numbers(
            "line one\nand then 0.42 here\n", "paper/main.tex", main=False
        ),
        project,
    )
    assert len(findings) == 1
    assert findings[0]["source"] == "results.json:Cd"
    assert findings[0]["file"] == "paper/main.tex"
    assert findings[0]["line"] == 2
    assert findings[0]["context"] == "and then 0.42 here"
    assert "results.json:Cd" in findings[0]["reason"]
    # The fix is to read it with calkit.sty, unless the document already
    # reads it through a json-to-latex stage's commands
    assert "\\ckvalue{results.json}{Cd}" in findings[0]["suggestion"]
    assert "json-to-latex" not in findings[0]["suggestion"]
    findings = find_retyped_values(
        find_typed_numbers("and then 0.42 here", "main.tex", main=False),
        project,
        {"results.json:Cd"},
    )
    assert "json-to-latex" in findings[0]["suggestion"]
    # Calkit's own commands are masked, whatever their paths and options
    assert (
        values(
            r"\ckvalue[round-precision=0.42]{runs/0.42.json}{Cd}"
            r" \cktable{tables/0.42} \ckinclude{text/0.42}"
            "\n\\ckvalue [.2f] {runs/0.42.json}\n  {Cd} \\cktable {t/0.42}",
            project,
        )
        == []
    )
    # In a project, the results files a document reads with \ckvalue are
    # within its reach, every number a key names at any depth but not those
    # in lists, as are those a json-to-latex stage reads, while what
    # Calkit writes for calkit.sty and tables stages write, one by one or in
    # a folder, aren't manuscripts
    for path, data in {
        "results/drag.json": {
            "Cd": 0.42,
            "cases": {"a": {"cp": 0.7321}},
            "runs": [{"Re": 12500}],
            "history": list(range(3000)),
        },
        "results/lift.json": {"Cl": 1.234},
        "results/wake.json": {"St": 0.215},
    }.items():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(data, f)
    files = {
        "paper/main.tex": (
            "\\documentclass{article}\n\\usepackage{calkit}\n"
            "\\begin{document}\n"
            "Read: \\ckvalue[.2f]{results/drag.json}{Cd}.\n"
            "Typed: 0.42 and 0.7321.\n"
            "Not typed: 1000 samples in 2019, run 12500.\n"
            "\\cktable{tables/summary}\n\\input{../gen/t2}\n"
            "\\end{document}\n"
        ),
        "paper/_calkit/values.tex": (
            "\\cksetvalue{results/drag.json}{Cd}{n}{0.42}\n"
        ),
        "tables/summary.tex": "0.42 & 0.7321 \\\\\n",
        "gen/t2.tex": "0.42 & 0.7321 \\\\\n",
        "other/main.tex": (
            "\\documentclass{article}\n\\begin{document}\n"
            "\\input{lift}\nTyped: 1.234 and 0.215.\n\\end{document}\n"
        ),
        "other/lift.tex": "\\newcommand\\lift[1][all]{1.234}\n",
    }
    for path, text in files.items():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
    stages = {
        "table": {
            "cmd": "python table.py",
            "wdir": "scripts",
            "outs": ["../tables/summary.tex"],
        },
        "tables": {"cmd": "python tables.py", "outs": ["gen"]},
        "paper": {
            "cmd": "calkit latex build -e tex --no-check paper/main.tex",
            "deps": [
                "paper/main.tex",
                "results/drag.json",
                "paper/calkit.sty",
                "paper/_calkit/values.tex",
                "tables/summary.tex",
            ],
            "outs": ["paper/main.pdf"],
        },
        "lift": {
            "cmd": "calkit latex from-json results/lift.json "
            "--output other/lift.tex",
            "deps": ["results/lift.json"],
            "outs": ["other/lift.tex"],
        },
        # Its output isn't input by any document, so it isn't the fix
        "wake": {
            "cmd": "calkit latex from-json results/wake.json "
            "--output other/wake.tex",
            "deps": ["results/wake.json"],
            "outs": ["other/wake.tex"],
        },
        "other": {
            "cmd": "calkit latex build other/main.tex",
            "deps": ["other/main.tex"],
            "outs": ["other/main.pdf"],
        },
    }
    retyped = find_literals_in_project(".", {}, stages)["retyped"]
    assert [(f["file"], f["value"], f["source"]) for f in retyped] == [
        ("other/main.tex", "1.234", "results/lift.json:Cl"),
        ("other/main.tex", "0.215", "results/wake.json:St"),
        ("paper/main.tex", "0.42", "results/drag.json:Cd"),
        ("paper/main.tex", "0.7321", "results/drag.json:cases.a.cp"),
    ]
    suggestions = [f["suggestion"] for f in retyped]
    assert "json-to-latex" in suggestions[0]
    assert "\\ckvalue{results/wake.json}{St}" in suggestions[1]
    assert "\\ckvalue{results/drag.json}{cases.a.cp}" in suggestions[3]


def test_find_unattributed_numbers(tmp_dir):
    def values(tex, project_values=None):
        with open("main.tex", "w") as f:
            f.write(tex)
        numbers, _, _ = find_document_numbers("main.tex", ".", {})
        return [
            (f["value"], f["line"], f["cited"])
            for f in find_unattributed_numbers(numbers, project_values)
        ]

    tex = (
        "The deficit was 0.47.\n"
        "Smith~\\cite{smith} reports 0.52.\n"
        "The pump draws 1.25 kW. % calkit: ignore, from its datasheet\n"
        "Python 3.13 fit 25\\% of 40 cases.\n"
    )
    # Not a version after a name, or a whole number that isn't a percentage
    assert values(tex) == [
        ("0.47", 1, False),
        ("0.52", 2, True),
        ("25%", 4, False),
    ]
    # One the project computes is left to find_retyped_values, but a
    # percentage isn't one for having a value's digits
    assert values(
        tex, {"0.47": "results.json:Deficit", "25": "results.json:N"}
    ) == [("0.52", 2, True), ("25%", 4, False)]


def test_find_typed_numbers() -> None:
    def texts(tex: str, main: bool = True, **options: bool) -> list[tuple]:
        return [
            (f["text"], f["line"], f["percent"], f["pair"])
            for f in find_typed_numbers(tex, "main.tex", main=main, **options)
        ]

    tex = (
        "\\documentclass[11pt]{article}\n"
        "\\setlength{\\parindent}{12pt}\n"
        "\\begin{abstract}We find 0.93.\\end{abstract}\n"
        "\\begin{document}\n"
        "\\section{Results}\n"
        "It was 0.56 $\\pm$ 0.05 in 2024, see Fig.~2, Table 12, and "
        "refs.~3, 14, and 15.\n"
        "On 15 August, 41 turbines ran at 1,300 kW, $3.2 \\times 10^{15}$.\n"
        "About 12.5\\% failed, with a bias of $-248$ in km$^{2}$.\n"
        "Read: \\ckvalue[.2f]{results.json}{slope}. % 0.99 in a comment\n"
        "\\includegraphics[width=0.45\\linewidth]{fig.png}\n"
        "A minipage of 0.3\\textwidth, eq.~\\eqref{eq:a}, and 3 cases.\n"
        "A tolerance of 0.001 is ignored. % calkit: ignore\n"
        "NO2 and 9pt and 1990s and version 3.13 aren't numbers.\n"
        "\\end{document}\n"
    )
    assert texts(tex) == [
        ("0.93", 3, False, None),
        ("0.56", 6, False, "0.56 ± 0.05"),
        ("0.05", 6, False, "0.56 ± 0.05"),
        ("41", 7, False, None),
        ("1,300", 7, False, None),
        ("3.2", 7, False, None),
        ("12.5", 8, True, None),
        ("248", 8, False, None),
        ("3", 11, False, None),
    ]
    # A sign is part of a number, and of its span, and an integer ending in
    # zeros may be rounded to its last nonzero digit
    found = {f["text"]: f for f in find_typed_numbers(tex, "main.tex")}
    assert found["248"]["value"] == -248
    assert tex[found["248"]["start"] : found["248"]["end"]] == "-248"
    assert found["1,300"]["unit"] == 1
    assert found["1,300"]["figures_unit"] == 100
    assert found["0.05"]["uncertainty"]
    # A file a document inputs has no preamble
    assert texts("Width 0.25 and 870.\n", main=False) == [
        ("0.25", 1, False, None),
        ("870", 1, False, None),
    ]
    metadata = (
        r"\addressline{10 Ocean Road}"
        r"\orcid{0000-0002-1234-5678}"
        r"\postcode{12345}"
        "\n\\def\\textpagefraction{.001}"
        "\n orcid=0000-0001-5108-998X"
        "\n\\author[1]{A. Author}[auid=12345678901,\n bioid=1]"
        "\n\\address[2]{2350 Example St, Springfield, 48109}"
        "\n\\affiliation[1]{organization={Example University},"
        "\n addressline={124 Example Rd.},\n postcode={14853}}"
        "\n\\affil{1,2}"
        "\n200s, 10x, 9pt, and 1990s."
    )
    unit_numbers = find_typed_numbers(metadata, "main.tex")
    assert [n["text"] for n in unit_numbers] == ["200", "10"]
    assert [n["suffix"] for n in unit_numbers] == ["s", "x"]
    exponent = find_typed_numbers(r"$10^{-300}$", "main.tex")[0]
    assert exponent["text"] == "10^{-300}"
    assert exponent["value"] == 1e-300
    assert r"$10^{-300}$"[exponent["start"] : exponent["end"]] == ("10^{-300}")
    assert [
        n["text"]
        for n in find_typed_numbers(
            "under 1\\%, greater than 10x, and <5.",
            "main.tex",
        )
    ] == ["1", "10", "5"]
    assert [
        n["constraint"]
        for n in find_typed_numbers(
            "under 1\\%, greater than 10x, and <5.",
            "main.tex",
        )
    ] == ["under", "greater than", "<"]
    assert texts("factor of 4 and 12") == [
        ("4", 1, False, None),
        ("12", 1, False, None),
    ]
    assert texts("factor of 4 and 12", ignore_small_integers=True) == [
        ("12", 1, False, None)
    ]
    assert texts("$12$ and 12", ignore_math_integers=True) == [
        ("12", 1, False, None)
    ]


def test_find_typed_numbers_shared_cases(tmp_dir) -> None:
    with open(TYPED_NUMBERS_PATH, encoding="utf-8") as f:
        cases = json.load(f)
    # What the browser extension's finder is tested against too
    for case in cases["numbers"]:
        found = [
            ("-" if n["negative"] else "") + n["text"]
            for n in find_typed_numbers(case["tex"], "main.tex", main=False)
        ]
        assert found == case.get("both", case.get("check")), case["tex"]
    # Whether a value a document can read is matched to a typed number
    for case in cases["matches"]:
        with open("results.json", "w") as f:
            json.dump({"other": 987654.25, "value": case["value"]}, f)
        with open("main.tex", "w") as f:
            f.write(
                "\\documentclass{article}\n\\usepackage{calkit}\n"
                "\\begin{document}\nRead \\ckvalue{results.json}{other}.\n"
                f"The value was {case['typed']} here.\n"
                "\\end{document}\n"
            )
        (number,) = check_document_values("main.tex", ck_info={}).numbers
        assert (number.status == "matches") == case.get(
            "both", case.get("check")
        ), case


def test_find_typed_numbers_ranges_math_and_names() -> None:
    def texts(tex: str, **options: bool) -> list[str]:
        return [
            n["text"] + n["suffix"]
            for n in find_typed_numbers(tex, "a.tex", main=False, **options)
        ]

    # Both ends of a range are found
    assert texts("It was 10-1000x faster") == ["10", "1000x"]
    assert texts("It was 1-10\\% better") == ["1", "10"]
    assert texts("From $5-3$ to $x-7$") == ["5", "3", "7"]
    # A name's number isn't a value
    assert texts("GPT-4.1, GPT-5.4 mini, and COVID-19") == []
    # Nor is an affiliation's mark, but one can be in its text
    assert texts("\\affil{1,2} \\affiliation{1}{Lab 14}") == ["14"]
    # Math is found however it's delimited, and an escaped $ isn't one
    assert texts("$x < 0$ and $y<5$ and 7", ignore_math_integers=True) == ["7"]
    for tex in [
        "\\begin{align} x &< 0 \\\\ y &= 12 \\end{align} 7",
        "\\[ x < 0 \\] 7",
        "\\( x < 0 \\) 7",
        "\\$7",
    ]:
        assert texts(tex, ignore_math_integers=True) == ["7"], tex


def test_find_typed_numbers_ignored_table() -> None:
    table = (
        "Before, 1.5.\n"
        "\\begin{tabular}{ll}%s\n"
        "a & 2.5 \\\\\n"
        "b & 3.5 \\\\\n"
        "\\end{tabular}\n"
        "After, 4.5.\n"
    )

    def texts(tex: str) -> list[tuple[str, int]]:
        found = find_typed_numbers(tex, "a.tex", main=False)
        return [(n["text"], n["line"]) for n in found]

    # As the browser extension does, ignoring where a table starts ignores
    # all of it, and nothing after it
    assert texts(table % " % calkit: ignore") == [("1.5", 1), ("4.5", 6)]
    assert texts(table % " % widths") == [
        ("1.5", 1),
        ("2.5", 3),
        ("3.5", 4),
        ("4.5", 6),
    ]


def _write_document_values_project(body: str) -> dict:
    os.makedirs("results", exist_ok=True)
    with open("results/values.json", "w") as f:
        json.dump(
            {
                "value": 1.01,
                "first": 0.42,
                "second": 0.42,
                "factor": 4,
                "scale": 1e-300,
            },
            f,
        )
    os.makedirs("paper", exist_ok=True)
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            f"\\begin{{document}}\n{body}\\end{{document}}\n"
        )
    return {
        "pipeline": {
            "stages": {
                "calculate": {
                    "kind": "python-script",
                    "script_path": "calculate.py",
                    "outputs": ["results/values.json"],
                }
            }
        }
    }


def test_check_document_values(tmp_dir) -> None:
    ck_info = _write_document_values_project(
        "A value under 1.01 is expected.\n"
        "The factor was 4.\n"
        "The scale is $10^{-300}$.\n"
        "It rose by 0.42 $\\pm$ 0.77.\n"
        "Read: \\ckvalue{results/values.json}{first}.\n"
        "\\subimport{parts/}{one}\n"
    )
    os.makedirs("paper/parts")
    with open("paper/parts/one.tex", "w") as f:
        f.write("Here, 0.31. \\input{two}\n")
    with open("paper/parts/two.tex", "w") as f:
        f.write("Then \\ckrefval{key}{name} and 0.32.\n")
    check = check_document_values("paper/main.tex", ck_info=ck_info)
    assert check.sources == [
        "paper/main.tex",
        "paper/parts/one.tex",
        "paper/parts/two.tex",
    ]
    assert check.n_read == 2
    assert [(n.text, n.status) for n in check.numbers] == [
        # A value near a threshold says nothing about it
        ("1.01", "no-source"),
        ("4", "matches"),
        ("10^{-300}", "matches"),
        ("0.42", "matches"),
        ("0.77", "no-source"),
        ("0.31", "no-source"),
        ("0.32", "no-source"),
    ]
    # Every candidate has the \ckvalue that would show it, the one already
    # read first
    assert check.numbers[3].suggestions == [
        "\\ckvalue[.2f]{results/values.json}{first}",
        "\\ckvalue[.2f]{results/values.json}{second}",
    ]


def test_fix_document_values_interactive(tmp_dir, monkeypatch, capsys) -> None:
    ck_info = _write_document_values_project(
        "The factor was 4.\n"
        "A 0.42 and B 0.42, C 0.42, D 0.42.\n"
        "Of 12.5\\%, all in $x < 7$ % note\n"
        "It ends 0.9\n"
    )
    check = check_document_values("paper/main.tex", ck_info=ck_info)
    assert [n.text for n in check.numbers] == [
        "4",
        *["0.42"] * 4,
        "12.5",
        "7",
        "0.9",
    ]
    choices = iter(["s", "2", "i", "s", "i", "i", "i", "i"])
    monkeypatch.setattr("builtins.input", lambda _: next(choices))
    replaced, ignored = fix_document_values(check, interactive=True)
    assert len(replaced) == 1
    assert len(ignored) == 5
    output = capsys.readouterr().out
    assert "A 0.42 and B 0.42, C 0.42, D 0.42." in output
    assert "Number: 0.42" in output
    with open("paper/main.tex") as f:
        text = f.read()
    # An ignored number has its line to itself, with no space added before
    # what follows it, and its percent sign stays with it
    assert (
        "The factor was 4.\n"
        "A \\ckvalue[.2f]{results/values.json}{second} and B "
        "0.42% calkit: ignore\n"
        ", C 0.42, D %\n"
        "0.42% calkit: ignore\n"
        ".\n"
        "Of 12.5\\%% calkit: ignore\n"
        ", all in $x < 7% calkit: ignore\n"
        "$ % note\n"
        "It ends 0.9 % calkit: ignore\n"
    ) in text
    # What was skipped is all that's left
    check = check_document_values("paper/main.tex", ck_info=ck_info)
    assert [n.text for n in check.numbers] == ["4", "0.42"]
    # Stopping keeps what was chosen before it
    choices = iter(["i", "q"])
    replaced, ignored = fix_document_values(check, interactive=True)
    assert (len(replaced), len(ignored)) == (0, 1)


def test_fix_document_values_from_notebook(tmp_dir, monkeypatch) -> None:
    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {},
        "cells": [
            {
                "cell_type": "code",
                "id": "fit",
                "metadata": {},
                "execution_count": 1,
                "source": "k = fit()\nprint(k)",
                "outputs": [
                    {
                        "output_type": "stream",
                        "name": "stdout",
                        "text": "0.7312\n",
                    }
                ],
            }
        ],
    }
    with open("fit.ipynb", "w") as f:
        json.dump(nb, f)
    ck_info = _write_document_values_project("The rate is 0.731.\n")
    ck_info["environments"] = {"py": {"kind": "uv", "path": "pyproject.toml"}}
    ck_info["pipeline"]["stages"]["fit"] = {
        "kind": "jupyter-notebook",
        "notebook_path": "fit.ipynb",
        "environment": "py",
    }
    calkit.save_calkit_info(ck_info)
    check = check_document_values("paper/main.tex")
    (number,) = check.numbers
    assert number.status == "no-source"
    (printed,) = number.printed
    assert (printed.notebook, printed.cell_id) == ("fit.ipynb", "fit")
    assert printed.variables[0] == "k"
    # It's only a guess, so it isn't replaced without asking
    assert fix_document_values(check) == ([], [])
    # Choosing it saves the variable from the cell, for the document to read
    choices = iter(["1", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(choices))
    replaced, _ = fix_document_values(check, interactive=True)
    assert len(replaced) == 1
    with open("paper/main.tex") as f:
        assert "The rate is \\ckvalue[.3f]{fit.ipynb}{k}." in f.read()
    stage = calkit.load_calkit_info()["pipeline"]["stages"]["fit"]
    assert stage["cell_outputs"] == [
        {"kind": "value", "cell_id": "fit", "variable_name": "k"}
    ]


def test_find_unattributed_numbers_markdown():
    def values(md):
        return [
            (f["value"], f["line"], f["cited"])
            for f in find_unattributed_markdown_numbers(md, "index.qmd")
        ]

    md = (
        "---\n"
        "title: Run 2.5\n"
        "---\n"
        "The rotation score exceeds $0.97$, and 12.5% of runs fail.\n"
        "The slope is `{python} f'{slope:.2f}'`, as `x = 0.33` shows.\n"
        "Liu et al. [@liu2025, p. 3.1] report 0.52, and @liu2025 0.61.\n"
        "See @fig-orbit-2.1 and [the data](https://example.com/v1.2).\n"
        "![Orbit](orbit.png){#fig-orbit width=50.5%}\n"
        "We used Python 3.13 and version 2.1 of it.\n"
        "The pump draws 1.25 kW. <!-- calkit: ignore, from its datasheet -->\n"
        "<!-- A note on 0.44 -->\n"
        "```python\n"
        "threshold = 0.25\n"
        "```\n"
        "It drifts by 0.003 ± 0.001 per step.\n"
        "The RMS is <!-- ckvalue r.json rms .4f -->0.2933<!-- /ckvalue -->.\n"
    )
    assert values(md) == [
        ("0.97", 4, False),
        ("12.5%", 4, False),
        ("0.52", 6, True),
        ("0.61", 6, True),
        ("0.003 ± 0.001", 15, False),
    ]
    # A long line, e.g., a Markdown paragraph, is shown around the number
    long = "Words " * 40 + "the score is 0.93 here " + "and more " * 40
    (finding,) = find_unattributed_markdown_numbers(long, "index.md")
    assert finding["context"].startswith("…")
    assert finding["context"].endswith("…")
    assert "the score is 0.93 here" in finding["context"]
    assert len(finding["context"]) < 140


def test_check_reproducibility_markdown_numbers(tmp_dir):
    # A notebook a Quarto stage renders is read cell by cell, and so is a
    # Markdown publication, but not a notebook a stage only executes
    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {},
        "cells": [
            {
                "cell_type": "markdown",
                "id": "a",
                "metadata": {},
                "source": ["# Results\n", "\n", "The score exceeds $0.97$."],
            },
            {
                "cell_type": "code",
                "id": "b",
                "metadata": {},
                "execution_count": None,
                "outputs": [],
                "source": "print(0.93)",
            },
        ],
    }
    for path in ["index.ipynb", "explore.ipynb"]:
        with open(path, "w") as f:
            json.dump(nb, f)
    with open("summary.md", "w") as f:
        f.write("Errors fell by 4.5%.\n")
    calkit.save_calkit_info(
        {
            "environments": {"py": {"kind": "uv", "path": "pyproject.toml"}},
            "publications": [{"path": "summary.md", "kind": "report"}],
            "pipeline": {
                "stages": {
                    "pub": {
                        "kind": "quarto",
                        "target_path": "index.ipynb",
                        "environment": "py",
                    },
                    "explore": {
                        "kind": "jupyter-notebook",
                        "notebook_path": "explore.ipynb",
                        "environment": "py",
                    },
                }
            },
        }
    )
    res = check_reproducibility()
    found = [
        (f["file"], f.get("cell"), f["line"], f["value"])
        for f in res.unattributed_numbers
    ]
    assert found == [
        ("index.ipynb", 0, 3, "0.97"),
        ("summary.md", None, 1, "4.5%"),
    ]
    out = subprocess.check_output(
        ["calkit", "check", "repro", "-c", "numbers"],
        text=True,
        env=os.environ | {"COLUMNS": "200"},
    )
    assert "index.ipynb cell 1, 3:" in out

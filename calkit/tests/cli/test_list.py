"""Tests for ``cli.list``."""

import json
import os
import subprocess
from unittest import mock

from typer.testing import CliRunner

import calkit
from calkit.cli.main.core import app as calkit_app


def test_list_environments(tmp_dir):
    subprocess.check_call("calkit list environments", shell=True)
    envs = {
        "py": {"kind": "uv-venv", "path": "requirements.txt"},
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump({"environments": envs}, f)
    out = subprocess.check_output(
        ["calkit", "list", "environments", "--json"], text=True
    )
    assert json.loads(out) == envs


def test_list_requirements(tmp_dir):
    subprocess.check_call(["calkit", "list", "reqs"])
    ck_info = {
        "requirements": [
            "git>=2.40",
            {
                "kind": "env-var",
                "name": "TOKEN",
                "setup_command": "claude setup-token",
            },
            {"kind": "aws-credentials", "account_id": "012345678901"},
            {"kind": "cpu-count", "min": 4},
        ],
        "environments": {
            "cluster": {
                "kind": "system",
                "requirements": [{"kind": "hostname", "matches": "*.edu"}],
            },
            "py": {"kind": "uv-venv", "path": "requirements.txt"},
            "site": {
                "kind": "switch",
                "switch": [
                    {
                        "when": [{"os_is": "linux"}],
                        "use": {
                            "kind": "system",
                            "requirements": ["sbatch"],
                        },
                    },
                    {"use": "cluster"},
                ],
            },
        },
        "pipeline": {
            "stages": {
                "fetch": {
                    "kind": "shell-command",
                    "command": "echo hi",
                    "requirements": [{"kind": "env-var", "name": "DATA"}],
                },
                "other": {"kind": "shell-command", "command": "echo hi"},
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # Each is normalized and says where it was declared
    out = subprocess.check_output(
        ["calkit", "list", "requirements", "--json"], text=True
    )
    reqs = json.loads(out)
    assert [(r["source"], r["name"]) for r in reqs] == [
        ("project", "git"),
        ("project", "TOKEN"),
        ("project", "aws-credentials-012345678901"),
        ("project", "cpu-count"),
        ("environment 'cluster'", "hostname"),
        ("environment 'site.1'", "sbatch"),
        ("stage 'fetch'", "DATA"),
    ]
    assert reqs[0]["version_spec"] == ">=2.40"
    assert reqs[1]["setup_command"] == "claude setup-token"
    out = subprocess.check_output(["calkit", "list", "reqs"], text=True)
    assert "Project:\n  - git (app)\n      version_spec: >=2.40" in out
    assert "setup_command: claude setup-token" in out
    assert "  - cpu-count\n      min: 4" in out
    assert "Environment 'cluster':\n  - hostname" in out
    assert "Stage 'fetch':\n  - DATA (env-var)" in out
    # A malformed one says where it is
    ck_info["pipeline"]["stages"]["fetch"]["requirements"] = [
        {"kind": "env-var"}
    ]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    res = subprocess.run(
        ["calkit", "list", "reqs"], capture_output=True, text=True
    )
    assert res.returncode != 0
    assert "In stage 'fetch'" in res.stderr + res.stdout


def test_list_releases(tmp_dir):
    # Internal releases are never published, so no lookup is attempted, but
    # a stray 'published' key must not override the status we determined
    releases = {
        "v1": {"kind": "project", "internal": True, "published": "bogus"},
        "v2": {"kind": "project", "internal": True, "path": "paper.pdf"},
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump({"releases": releases}, f)
    out = subprocess.check_output(
        ["calkit", "list", "releases", "--json"], text=True
    )
    parsed = json.loads(out)
    assert parsed["v1"]["published"] is None
    assert parsed["v2"]["published"] is None
    assert parsed["v2"]["path"] == "paper.pdf"
    out = subprocess.check_output(["calkit", "list", "releases"], text=True)
    assert "v1:" in out
    assert "    kind: project" in out
    assert "bogus" not in out


def test_list_installed() -> None:
    runner = CliRunner()
    registry = {"uv": {}, "pixi": {}}
    log = [
        {"app": "uv", "installed_at": "2026-01-01T00:00:00+00:00"},
        # An app the registry no longer carries, which is still reported
        {"app": "gone", "installed_at": "2026-01-02T00:00:00+00:00"},
    ]
    found = {"uv": "/bin/uv", "gone": "/bin/gone"}
    # By default only what's installed is listed, by resolved path, and
    # what Calkit installed is marked
    with mock.patch.multiple(
        "calkit.install",
        INSTALLERS=registry,
        read_install_log=mock.Mock(return_value=log),
        find=mock.Mock(side_effect=found.get),
    ):
        result = runner.invoke(calkit_app, ["list", "installed"])
        assert result.exit_code == 0
        assert "/bin/uv" in result.output
        assert "installed by Calkit 2026-01-01" in result.output
        assert "gone" in result.output
        assert "pixi" not in result.output
        # --all says which ones are missing rather than omitting them
        result = runner.invoke(calkit_app, ["list", "installed", "--all"])
        assert result.exit_code == 0
        assert "pixi" in result.output
        assert "not installed" in result.output
        result = runner.invoke(calkit_app, ["list", "installed", "--json"])
        apps = json.loads(result.output)
        assert {app["name"] for app in apps} == {"uv", "gone"}
        assert all(app["installed"] for app in apps)
        uv = [app for app in apps if app["name"] == "uv"][0]
        assert uv["path"] == "/bin/uv"
        assert uv["installed_by_calkit"] == "2026-01-01T00:00:00+00:00"
        result = runner.invoke(
            calkit_app, ["list", "installed", "--all", "--json"]
        )
        apps = json.loads(result.output)
        assert {app["name"] for app in apps} == {"uv", "pixi", "gone"}
        assert [app for app in apps if app["name"] == "pixi"][0][
            "installed_by_calkit"
        ] is None
    # Nothing installed says so rather than printing an empty listing
    with mock.patch.multiple(
        "calkit.install",
        INSTALLERS={},
        read_install_log=mock.Mock(return_value=[]),
        find=mock.Mock(return_value=None),
    ):
        result = runner.invoke(calkit_app, ["list", "installed"])
        assert result.exit_code == 0
        assert "No apps installed" in result.output


def test_list_templates():
    # Templates are grouped by kind, since they aren't interchangeable.
    out = subprocess.check_output(["calkit", "list", "templates"], text=True)
    assert "latex:" in out and "project:" in out
    # A LaTeX template is named within the package; a project template
    # names a project on a hub, so it isn't `project/example-r`
    assert "  latex/article" in out
    assert "  calkit/example-r" in out
    assert "project/example-r" not in out
    # Each one says what it is, which is the point of a listing
    assert "Article (generic)" in out
    out = subprocess.check_output(
        ["calkit", "list", "templates", "--json"], text=True
    )
    groups = json.loads(out)
    assert set(groups) == {"latex", "typst", "project"}
    assert "latex/article" in [t["name"] for t in groups["latex"]]
    assert "typst/ieee" in [t["name"] for t in groups["typst"]]
    assert all(t["title"] for t in groups["project"])
    # One kind at a time, for a picker that only wants one
    out = subprocess.check_output(
        ["calkit", "list", "templates", "--kind", "project", "--json"],
        text=True,
    )
    assert set(json.loads(out)) == {"project"}
    assert (
        subprocess.call(
            ["calkit", "list", "templates", "--kind", "nope"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        != 0
    )


def test_list_stages(tmp_dir):
    subprocess.check_call("calkit list stages", shell=True)
    ck_info = {
        "pipeline": {
            "stages": {
                "stage1": {
                    "kind": "python-script",
                    "script_path": "train.py",
                    "environment": "_system",
                },
                "stage2": {
                    "kind": "shell-command",
                    "command": "echo Hello",
                    "environment": "_system",
                },
            }
        }
    }
    with open("train.py", "w") as f:
        f.write("print('Training...')\n")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    out = subprocess.check_output("calkit list stages", shell=True, text=True)
    assert "stage1" in out
    assert "stage2" in out
    out = subprocess.check_output(
        "calkit list stages --kind python-script", shell=True, text=True
    )
    assert "stage1" in out
    assert "stage2" not in out
    # Test the --stale option by making stage2 stale
    subprocess.check_call(["ck", "run", "stage1"])
    out = subprocess.check_output(
        ["calkit", "list", "stages", "--stale"], text=True
    )
    assert "stage1" not in out
    assert "stage2" in out
    # JSON output includes each stage's definition, and respects the filters
    out = subprocess.check_output(
        ["calkit", "list", "stages", "--json"], text=True
    )
    stages_json = json.loads(out)
    assert set(stages_json) == {"stage1", "stage2"}
    assert stages_json["stage2"]["command"] == "echo Hello"
    out = subprocess.check_output(
        ["calkit", "list", "stages", "--kind", "python-script", "--json"],
        text=True,
    )
    assert set(json.loads(out)) == {"stage1"}
    # Subprojects' stages are listed as 'calkit run' addresses them
    os.makedirs("sub/nested")
    with open("sub/calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "subprojects": [{"path": "nested"}],
                "pipeline": {
                    "stages": {"s": ck_info["pipeline"]["stages"]["stage2"]}
                },
            },
            f,
        )
    with open("sub/nested/calkit.yaml", "w") as f:
        calkit.ryaml.dump({"pipeline": {"stages": {"n": {}}}}, f)
    ck_info["subprojects"] = [{"path": "sub"}]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    out = subprocess.check_output(["calkit", "list", "stages"], text=True)
    assert out.split() == ["stage1", "stage2", "sub:s", "sub/nested:n"]


def test_list_subprojects(tmp_dir):
    out = subprocess.check_output(["calkit", "list", "subprojects"], text=True)
    assert out == ""
    os.makedirs("a/b")
    os.makedirs("c")
    os.makedirs("missing-config")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "subprojects": [
                    {"path": "a", "description": "The A one."},
                    {"path": "c"},
                    # Skipped, as 'calkit run' skips it
                    {"path": "missing-config"},
                ]
            },
            f,
        )
    # A nested one, and one naming its parent, which isn't repeated
    with open("a/calkit.yaml", "w") as f:
        calkit.ryaml.dump({"subprojects": [{"path": "b"}, {"path": ".."}]}, f)
    for path in ["a/b", "c"]:
        with open(f"{path}/calkit.yaml", "w") as f:
            calkit.ryaml.dump({}, f)
    out = subprocess.check_output(["calkit", "list", "subprojects"], text=True)
    assert out.split() == ["a", "a/b", "c"]
    out = subprocess.check_output(
        ["calkit", "list", "subprojects", "--json"], text=True
    )
    assert json.loads(out) == {
        "a": {"parent": ".", "description": "The A one."},
        "a/b": {"parent": "a", "description": None},
        "c": {"parent": ".", "description": None},
    }


def test_list_latex_diffs(tmp_dir):
    def commit(message: str) -> None:
        subprocess.check_call(["git", "add", "-A"])
        subprocess.check_call(
            [
                "git",
                "-c",
                "user.email=t@e.com",
                "-c",
                "user.name=T",
                "commit",
                "-qm",
                message,
            ]
        )

    def listed() -> dict:
        out = subprocess.check_output(
            ["calkit", "list", "latex-diffs", "--json"], text=True
        )
        return {diff["stage"]: diff for diff in json.loads(out)}

    subprocess.check_call(["git", "init", "-q", "-b", "main", "."])
    subprocess.check_call(["calkit", "dvc", "init", "-q"])
    os.makedirs("paper")
    with open("paper/main.tex", "w") as f:
        f.write("Hello\n")
    ck_info = {
        "environments": {"tex": {"kind": "docker", "image": "texlive"}},
        "pipeline": {
            "stages": {
                "paper": {
                    "kind": "latex",
                    "environment": "tex",
                    "target_path": "paper/main.tex",
                    "diffs": ["v1", ["v1", "v2"]],
                }
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    commit("first")
    subprocess.check_call(["git", "tag", "v1"])
    subprocess.check_call(["git", "tag", "v2"])
    diffs = listed()
    # A bare revision is compared with the working tree, and nothing has
    # been built yet
    assert diffs["paper-diff-v1"] == {
        "path": ".calkit/latex-diffs/v1/paper/main.pdf",
        "document": "paper/main.tex",
        "latex_stage": "paper",
        "stage": "paper-diff-v1",
        "from_ref": "v1",
        "to_ref": None,
        "status": "not built",
    }
    assert diffs["paper-diff-v1-v2"]["to_ref"] == "v2"
    assert diffs["paper-diff-v1-v2"]["status"] == "not built"
    # Once built it's current, until something it reads changes
    os.makedirs(".calkit/env-locks/tex")
    with open(".calkit/env-locks/tex/arm64.json", "w") as f:
        f.write("{}\n")
    out = ".calkit/latex-diffs/v1/paper/main.pdf"
    os.makedirs(os.path.dirname(out))
    with open(out, "w") as f:
        f.write("diff\n")
    subprocess.check_call(["calkit", "dvc", "commit", "-qf", "paper-diff-v1"])
    assert listed()["paper-diff-v1"]["status"] == "up to date"
    with open("paper/main.tex", "a") as f:
        f.write("More\n")
    assert listed()["paper-diff-v1"]["status"] == "stale"
    # The human-readable listing says what each compares
    out = subprocess.check_output(["calkit", "list", "latex-diffs"], text=True)
    assert "- path: .calkit/latex-diffs/v1/paper/main.pdf" in out
    assert "to: working tree" in out
    assert "status: stale" in out


def test_list_results(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    os.makedirs("results")
    with open("results/metrics.json", "w") as f:
        f.write("{}")
    out = subprocess.check_output(
        ["calkit", "list", "results", "--json"], text=True
    )
    entries = json.loads(out)
    paths = [e["path"] for e in entries]
    assert "results/metrics.json" in paths
    assert all(
        e["detected"] for e in entries if e["path"] == "results/metrics.json"
    )
    # --declared-only skips auto-detection
    out = subprocess.check_output(
        ["calkit", "list", "results", "--json", "--declared-only"], text=True
    )
    assert json.loads(out) == []
    # A result is declared by its output's kind, or in results, with a key
    # for part of a file, and shown with its named values, or its keys
    with open("results/fit.json", "w") as f:
        json.dump({"slope": 2.0, "r2": 0.99, "n": 50}, f)
    with open("results/sweep.json", "w") as f:
        json.dump({"best": {"x": 3, "y": 1.5}, "all": [1, 2]}, f)
    with open("results/other.json", "w") as f:
        json.dump({"a": 1}, f)
    ck_info = calkit.load_calkit_info()
    ck_info["results"] = [
        {
            "path": "results/sweep.json",
            "key": "best",
            "name": "sweep-best",
            "title": "Best point of the sweep",
        }
    ]
    ck_info["pipeline"] = {
        "stages": {
            "fit": {
                "kind": "shell-command",
                "command": "echo",
                "outputs": [
                    {
                        "path": "results/fit.json",
                        "kind": "result",
                        "name": "fit",
                        "title": "Line fit",
                        "values": [{"name": "fit-slope", "key": "slope"}],
                    },
                    {
                        "path": "results/other.json",
                        "values": [{"name": "other-a", "key": "a"}],
                    },
                ],
            }
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    out = subprocess.check_output(
        ["calkit", "list", "results", "--json"], text=True
    )
    entries = {e.get("name") or e["path"]: e for e in json.loads(out)}
    assert entries["fit"]["detected"] is False
    assert entries["fit"]["stages"] == ["fit"]
    assert [
        (v["name"], v["key"], v["value"]) for v in entries["fit"]["values"]
    ] == [("fit-slope", "slope", "2.0")]
    assert [
        (v["key"], v["value"]) for v in entries["sweep-best"]["values"]
    ] == [
        ("best.x", "3"),
        ("best.y", "1.5"),
    ]
    # Naming an output's values doesn't make it a result
    assert entries["results/other.json"]["detected"] is True
    assert "values" not in entries["results/other.json"]
    out = subprocess.check_output(["calkit", "list", "results"], text=True)
    assert "fit: Line fit" in out
    assert "results/fit.json, from fit" in out
    assert "fit-slope" in out and "2.0" in out
    assert "sweep-best: Best point of the sweep" in out
    assert "results/sweep.json at best" in out
    found = out.split("Not declared")[1]
    assert "results/other.json" in found and "results/fit.json" not in found
    out = subprocess.check_output(
        ["calkit", "list", "results", "--declared-only"], text=True
    )
    assert "Not declared" not in out
    # Showing one by name shows its part of the file
    out = subprocess.check_output(
        ["calkit", "show", "result", "sweep-best"], text=True
    )
    assert "sweep-best: Best point of the sweep" in out
    assert "best.x" in out and "all" not in out


def test_list_presentations(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    os.makedirs("slides")
    with open("slides/deck.pdf", "w") as f:
        f.write("%PDF-1.4")
    out = subprocess.check_output(
        ["calkit", "list", "presentations", "--json"], text=True
    )
    paths = [e["path"] for e in json.loads(out)]
    assert "slides/deck.pdf" in paths


def test_list_questions(tmp_dir):
    def ls(*args: str) -> str:
        return subprocess.check_output(["calkit", "ls", "q", *args], text=True)

    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(["calkit", "new", "question", "Does it work?"])
    ck_info = calkit.load_calkit_info()
    ada = {"name": "Ada", "email": "ada@example.org"}
    ck_info["questions"].append(
        {
            "question": "What is the effect?",
            "hypothesis": "It improves performance.",
            "answer": "It improves performance by 10%.",
            "evidence": [{"kind": "figure", "path": "figures/p.png"}],
            "validations": [{"by": ada, "date": "2026-10-04"}],
        }
    )
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # One line each, with a dash for what each doesn't have yet
    assert ls().splitlines() == [
        "1. - - - -  Does it work?",
        "2. H A - V  What is the effect?",
    ]
    rows = json.loads(ls("--json"))
    assert rows[0]["question"] == "Does it work?"
    assert not rows[0]["answered"] and rows[0]["project"] is None
    assert rows[1]["hypothesis"] and rows[1]["status"] == "missing"
    assert rows[1]["verification_status"] == "none"
    assert rows[1]["validation_status"] == "current"
    # Subprojects' are listed too, numbered within each
    os.makedirs("sub/nested")
    with open("sub/calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {"questions": ["Sub?"], "subprojects": [{"path": "nested"}]}, f
        )
    with open("sub/nested/calkit.yaml", "w") as f:
        calkit.ryaml.dump({"questions": ["How accurate?"]}, f)
    ck_info["subprojects"] = [{"path": "sub"}]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    lines = ls().splitlines()
    assert "sub: 1. - - - -  Sub?" in lines
    assert "sub/nested: 1. - - - -  How accurate?" in lines
    assert json.loads(ls("--json"))[-1]["project"] == "sub/nested"


def test_list_comments(tmp_dir):
    def ck(*args: str) -> str:
        return subprocess.run(
            ["calkit", *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    INTRO = "% COMMENT id=aaaa0001\n%   A:\n%     Why?\nIntro text.\n"
    NOTE = (
        "# Note\n\n<!-- COMMENT id=bbbb0002 resolved=true\n  B:\n    Hm.\n"
        "-->\nSome text.\n"
    )
    os.makedirs("paper")
    with open("paper/main.tex", "w") as f:
        f.write("\\input{intro}\n\nA paragraph.\n")
    with open("paper/intro.tex", "w") as f:
        f.write(INTRO)
    os.makedirs("docs")
    with open("docs/note.md", "w") as f:
        f.write(NOTE)
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "paper": {
                            "kind": "latex",
                            "target_path": "main.tex",
                            "wdir": "paper",
                            "environment": "_system",
                        },
                        "note": {
                            "kind": "markdown",
                            "target_path": "docs/note.md",
                            "pdf": {"environment": "_system"},
                        },
                    }
                }
            },
            f,
        )
    with open("README.md", "w") as f:
        f.write("% COMMENT id=cccc0003\n%   C:\n%     Not built.\nText.\n")
    # Without a path, every document built into a PDF is listed, with the
    # files it inputs, but nothing else
    listed = json.loads(ck("list", "comments", "--json"))
    assert [(c["path"], c["id"]) for c in listed] == [
        ("paper/intro.tex", "aaaa0001"),
        ("docs/note.md", "bbbb0002"),
    ]
    assert listed[1]["anchor"]["text"] == "Some text."
    # With one, only that document is, and open threads can be picked out
    listed = json.loads(ck("list", "comments", "docs/note.md", "--json"))
    assert [c["id"] for c in listed] == ["bbbb0002"]
    assert "bbbb0002" not in ck("list", "comments", "-u")
    assert "paper/intro.tex:1 [aaaa0001]" in ck("list", "comments")
    res = subprocess.run(
        ["calkit", "list", "comments", "missing.md"], capture_output=True
    )
    assert res.returncode != 0
    # So is a document declared without a stage, whose threads are found
    # by ID too, and a Typst file's are only its line comments
    os.makedirs("drafts")
    with open("drafts/d.typ", "w") as f:
        f.write(
            "% COMMENT id=dddd0004\n%   D:\n%     Prose in Typst.\n\n"
            "// COMMENT id=eeee0005\n//   E:\n//     Typst's.\nText.\n"
        )
    ck_info = calkit.load_calkit_info()
    ck_info["documents"] = [{"path": "drafts/d.typ", "title": "D"}]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    listed = json.loads(ck("list", "comments", "--json"))
    assert [c["id"] for c in listed][-1:] == ["eeee0005"]
    assert "dddd0004" not in [c["id"] for c in listed]
    ck("update", "comment", "--id", "eeee0005", "--resolve")
    with open("drafts/d.typ") as f:
        assert "// COMMENT id=eeee0005 resolved=true\n" in f.read()


def test_list_remotes(tmp_dir):
    # Outside a repo: should warn but not fail
    result = subprocess.run(
        ["calkit", "list", "remotes"], capture_output=True, text=True
    )
    assert result.returncode == 0
    # Inside a repo with a Git remote and a DVC remote
    subprocess.check_call(["git", "init"])
    subprocess.check_call(
        ["git", "remote", "add", "origin", "https://github.com/test/repo.git"]
    )
    subprocess.check_call(["dvc", "init", "-q"])
    subprocess.check_call(
        ["dvc", "remote", "add", "myremote", "s3://my-bucket/dvc"]
    )
    out = subprocess.check_output(["calkit", "list", "remotes"], text=True)
    assert "(Git) origin: https://github.com/test/repo.git" in out
    assert "(DVC) myremote: s3://my-bucket/dvc" in out
    out = subprocess.check_output(
        ["calkit", "list", "remotes", "--json"], text=True
    )
    assert json.loads(out) == {
        "git": {"origin": "https://github.com/test/repo.git"},
        "dvc": {"myremote": "s3://my-bucket/dvc"},
    }


def test_list_objects_json(tmp_dir):
    ck_info = {
        "notebooks": [{"path": "nb.ipynb", "title": "My notebook"}],
        "publications": [{"path": "paper.pdf", "kind": "journal-article"}],
        "references": [{"path": "refs.bib", "key": "my-refs"}],
        "procedures": {"proc1": {"title": "Do the thing"}},
        "misc": [{"path": "rig.jpg", "created_by": {"email": "me@x.edu"}}],
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    out = subprocess.check_output(
        ["calkit", "list", "notebooks", "--json"], text=True
    )
    assert json.loads(out) == ck_info["notebooks"]
    out = subprocess.check_output(
        ["calkit", "list", "publications", "--json"], text=True
    )
    assert json.loads(out) == ck_info["publications"]
    out = subprocess.check_output(
        ["calkit", "list", "references", "--json"], text=True
    )
    assert json.loads(out) == ck_info["references"]
    out = subprocess.check_output(
        ["calkit", "list", "misc", "--json"], text=True
    )
    assert json.loads(out) == ck_info["misc"]
    out = subprocess.check_output(
        ["calkit", "list", "procedures", "--json"], text=True
    )
    assert json.loads(out) == ["proc1"]
    # Installers come from a static registry, not the project
    out = subprocess.check_output(
        ["calkit", "list", "installers", "--json"], text=True
    )
    installers = json.loads(out)
    by_name = {i["name"]: i for i in installers}
    assert "uv" in by_name
    assert "unix" in by_name["uv"]["scripts"]
    assert "rustup" in by_name["cargo"]["aliases"]


def test_list_tables(tmp_dir):
    import git

    git.Repo.init()
    os.makedirs("results", exist_ok=True)
    with open("results/kernels.csv", "w") as f:
        f.write(
            "kernel,registers_baseline,registers_mod\nmicrophysics,255,153\n"
        )
    with open("results/summary.json", "w") as f:
        f.write("{}")
    ck_info = {
        "tables": [
            {"path": "results/kernels.csv", "title": "Kernel resources"}
        ],
        "pipeline": {
            "stages": {
                "export": {
                    "kind": "shell-command",
                    "command": "echo hi",
                    "outputs": ["results/kernels.csv"],
                }
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    out = subprocess.check_output(
        ["calkit", "list", "tables", "--json"], text=True
    )
    tables = {t["path"]: t for t in json.loads(out)}
    assert tables["results/kernels.csv"]["title"] == "Kernel resources"
    assert tables["results/kernels.csv"]["stages"] == ["export"]
    assert "results/summary.json" not in tables
    # The column names can be read from the header, which is how a
    # listing shows which table holds what
    out = subprocess.check_output(
        ["calkit", "list", "tables", "--columns", "--json"], text=True
    )
    tables = {t["path"]: t for t in json.loads(out)}
    assert tables["results/kernels.csv"]["columns"] == [
        "kernel",
        "registers_baseline",
        "registers_mod",
    ]
    # Human-readable output names the path and its title
    out = subprocess.check_output(["calkit", "list", "tables"], text=True)
    assert "results/kernels.csv" in out
    assert "Kernel resources" in out


def test_list_kits(kit_project, tmp_path):
    from typer.testing import CliRunner

    import calkit.kits
    from calkit.cli.main import app

    runner = CliRunner()
    res = runner.invoke(app, ["list", "kits"])
    assert res.exit_code == 0, res.stdout
    assert "No kits recorded" in res.stdout
    kit, manifest = calkit.kits.write_copy(
        "figures/fig.png", str(tmp_path / "fig.calkit.png"), up_to_date=True
    )
    tag_name = calkit.kits.record(kit, manifest)
    assert manifest.source.commit_sha is not None
    res = runner.invoke(app, ["list", "kits"])
    assert res.exit_code == 0, res.stdout
    assert f"figures/fig.png at {manifest.source.commit_sha[:7]}" in res.stdout
    assert tag_name in res.stdout
    res = runner.invoke(app, ["list", "kits", "--json"])
    assert res.exit_code == 0, res.stdout
    assert json.loads(res.stdout)[0]["name"] == tag_name


def test_list_values_and_documents(tmp_dir):
    os.makedirs("results")
    with open("results/fit.json", "w") as f:
        json.dump({"fit": {"slope": 2.5}, "r2": 0.9}, f)
    with open("fit.png", "wb") as f:
        f.write(b"png")
    ck_info = {
        "results": [{"path": "results/fit.json", "key": "r2", "name": "r2"}],
        "publications": [{"path": "paper/main.pdf", "kind": "report"}],
        "presentations": [{"path": "talk.pdf", "kind": "slides"}],
        "documents": [{"path": "notes.md"}],
        "pipeline": {
            "stages": {
                "fit": {
                    "kind": "command",
                    "command": "true",
                    "outputs": [
                        {
                            "path": "results/fit.json",
                            "kind": "result",
                            "name": "fit",
                            "title": "Fit",
                            "values": [{"name": "slope", "key": "fit.slope"}],
                        },
                        {
                            "path": "fit.png",
                            "kind": "figure",
                            "name": "fit-plot",
                            "title": "The fit",
                        },
                    ],
                }
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    runner = CliRunner()
    result = runner.invoke(calkit_app, ["list", "vals", "--json"])
    assert result.exit_code == 0, result.output
    values = json.loads(result.output)
    assert [
        (v["name"], v["key"], v["value"], v["stages"]) for v in values
    ] == [("slope", "fit.slope", 2.5, ["fit"])]
    result = runner.invoke(calkit_app, ["ls", "docs", "--json"])
    assert result.exit_code == 0, result.output
    assert [(d["path"], d["type"]) for d in json.loads(result.output)] == [
        ("paper/main.pdf", "publication"),
        ("talk.pdf", "presentation"),
        ("notes.md", "document"),
    ]
    # A figure named and titled on its stage's output is listed so
    result = runner.invoke(calkit_app, ["list", "figures", "--json"])
    (fig,) = [f for f in json.loads(result.output) if f["path"] == "fit.png"]
    assert (fig["name"], fig["title"]) == ("fit-plot", "The fit")
    # Shown by name
    result = runner.invoke(calkit_app, ["show", "result", "fit", "--json"])
    assert result.exit_code == 0, result.output
    assert {"key": "r2", "value": "0.9", "type": "float"} in json.loads(
        result.output
    )

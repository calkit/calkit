"""Tests for ``cli.delete``."""

import json
import os
import subprocess

import git
import pytest

import calkit


def test_rm_question(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(["calkit", "new", "question", "First question?"])
    subprocess.check_call(["calkit", "new", "question", "Second question?"])
    assert calkit.load_calkit_info()["questions"] == [
        "First question?",
        "Second question?",
    ]
    # Remove the first (1-indexed)
    subprocess.check_call(["calkit", "rm", "question", "1"])
    assert calkit.load_calkit_info()["questions"] == ["Second question?"]
    # Out-of-range index fails
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.check_call(["calkit", "rm", "question", "5"])


def test_rm_release(tmp_dir, monkeypatch, httpserver):
    monkeypatch.setenv(
        "CALKIT_INVENIO_BASE_URL_ZENODO", httpserver.url_for("").rstrip("/")
    )
    monkeypatch.setenv("ZENODO_TOKEN", "test-token")
    httpserver.expect_request("/records/1", method="GET").respond_with_json(
        {"id": "1"}
    )
    for record_id in ["2", "3", "4"]:
        httpserver.expect_request(
            f"/records/{record_id}", method="GET"
        ).respond_with_json({"message": "Not registered"}, status=404)
        httpserver.expect_request(
            f"/records/{record_id}/draft", method="DELETE"
        ).respond_with_data("", status=204)
    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info |= {"owner": "someone", "name": "test-project", "releases": {}}
    for n in ["1", "2", "3", "4"]:
        name = f"v0.{n}.0"
        ck_info["releases"][name] = {
            "kind": "project",
            "path": ".",
            "date": f"2026-0{n}-01",
            "publisher": "zenodo",
            "record_id": n,
            "doi": f"10.5072/zenodo.{n}",
        }
        # What's uploaded is ignored; what describes it is committed
        os.makedirs(f".calkit/releases/{name}/files")
        for path, text in {
            ".gitignore": "/files\n",
            "dvc-md5s.yaml": "{}\n",
            "files/archive.zip": "zip",
        }.items():
            with open(f".calkit/releases/{name}/{path}", "w") as f:
                f.write(text)
    calkit.save_calkit_info(ck_info)
    with open("README.md", "w") as f:
        f.write(
            "# Test\n\n[![DOI](https://zenodo.org/badge/DOI/"
            "10.5072/zenodo.4.svg)](https://doi.org/10.5072/zenodo.4)\n"
        )
    with open("notes.txt", "w") as f:
        f.write("Mine\n")
    repo = git.Repo()
    repo.git.add(["calkit.yaml", "README.md", ".calkit/releases"])
    repo.git.commit(["-m", "Add releases"])

    def get_deleted() -> list[str]:
        return [
            request.path
            for request, _ in httpserver.log
            if request.method == "DELETE"
        ]

    # A published release stays, on the service and here
    result = subprocess.run(
        ["calkit", "rm", "release", "v0.1.0"], capture_output=True, text=True
    )
    assert result.returncode != 0
    assert "published on Zenodo" in result.stderr + result.stdout
    assert get_deleted() == []
    assert repo.git.status(["--porcelain"]) == "?? notes.txt"
    # A draft is deleted from both, in a commit of only what that changed
    repo.git.add("notes.txt")
    subprocess.check_call(["calkit", "rm", "release", "v0.4.0"])
    assert get_deleted() == ["/records/4/draft"]
    assert "v0.4.0" not in calkit.load_calkit_info()["releases"]
    assert not os.path.exists(".calkit/releases/v0.4.0")
    assert repo.head.commit.message.strip() == "Delete release v0.4.0"
    assert sorted(repo.head.commit.stats.files) == [
        ".calkit/releases/v0.4.0/.gitignore",
        ".calkit/releases/v0.4.0/dvc-md5s.yaml",
        "README.md",
        "calkit.yaml",
    ]
    assert "zenodo.3.svg" in repo.git.show("HEAD:README.md")
    assert repo.git.status(["--porcelain"]) == "A  notes.txt"
    # The same through update
    subprocess.check_call(
        ["calkit", "update", "release", "--name", "v0.3.0", "--delete"]
    )
    assert get_deleted()[-1] == "/records/3/draft"
    assert repo.head.commit.message.strip() == "Delete release v0.3.0"
    assert set(calkit.load_calkit_info()["releases"]) == {"v0.1.0", "v0.2.0"}
    # Left for the user to commit
    n_commits = len(list(repo.iter_commits()))
    subprocess.check_call(["calkit", "rm", "release", "v0.2.0", "--no-commit"])
    assert get_deleted()[-1] == "/records/2/draft"
    assert len(list(repo.iter_commits())) == n_commits
    assert set(calkit.load_calkit_info()["releases"]) == {"v0.1.0"}
    assert " M calkit.yaml" in repo.git.status(["--porcelain"]).split("\n")


def test_delete_comment(tmp_dir):
    def ck(*args: str) -> str:
        return subprocess.run(
            ["calkit", *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    os.makedirs("paper")
    with open("paper/main.tex", "w") as f:
        f.write("\\input{intro}\n\nA paragraph.\n")
    with open("paper/intro.tex", "w") as f:
        f.write("% COMMENT id=aaaa0001\n%   A:\n%     Why?\nIntro text.\n")
    with open("note.md", "w") as f:
        f.write("<!-- COMMENT id=bbbb0002\n  B:\n    Hm.\n-->\nSome text.\n")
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
                            "target_path": "note.md",
                            "pdf": {"environment": "_system"},
                        },
                    }
                }
            },
            f,
        )
    # By ID, from any of the project's documents, or by line in a file,
    # leaving the rest of it alone
    ck("delete", "comment", "--id", "aaaa0001")
    with open("paper/intro.tex") as f:
        assert f.read() == "Intro text.\n"
    ck("delete", "comment", "note.md", "-l", "3")
    with open("note.md") as f:
        assert f.read() == "Some text.\n"
    assert json.loads(ck("list", "comments", "--json")) == []
    for args in [
        ["delete", "comment", "--id", "nope"],
        ["delete", "comment", "-l", "1"],
    ]:
        res = subprocess.run(["calkit", *args], capture_output=True)
        assert res.returncode != 0, args

"""Tests for ``calkit.cli.import_``."""

import os
import subprocess
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

import pytest


def test_import_zenodo(tmp_dir: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import hashlib

    import requests
    from typer.testing import CliRunner

    import calkit
    from calkit.cli.main import app

    runner = CliRunner()
    contents = {"a.csv": b"a,b\n1,2\n", "b.txt": b"corrupted"}
    # Fetched by its concept ID, which resolves to the latest version
    record: dict = {
        "id": 124,
        "metadata": {"title": "Some data"},
        "doi": "10.5281/zenodo.124",
        "files": [
            {
                "key": "a.csv",
                "checksum": "md5:"
                + hashlib.md5(contents["a.csv"]).hexdigest(),
                "links": {"self": "https://zenodo.example/a.csv"},
            },
            {
                "key": "b.txt",
                "checksum": "md5:" + hashlib.md5(b"original").hexdigest(),
                "links": {"self": "https://zenodo.example/b.txt"},
            },
        ],
    }
    record_paths = []
    download_kwargs = []

    # Mock Zenodo's API and its file downloads
    def get_record(path: str, **kwargs: Any) -> dict:
        record_paths.append(path)
        return record

    def get_file(url: str, **kwargs: Any) -> nullcontext:
        download_kwargs.append(kwargs)
        if url.endswith("/down"):
            raise requests.ConnectionError("Connection refused")
        content = contents[url.rsplit("/", 1)[1]]
        return nullcontext(
            SimpleNamespace(
                raise_for_status=lambda: None,
                iter_content=lambda chunk_size: [content],
            )
        )

    monkeypatch.setattr(calkit.invenio, "get", get_record)
    monkeypatch.setattr(requests, "get", get_file)
    subprocess.run(["calkit", "init"], check=True)
    # Anything that isn't a Zenodo record is turned away
    for src in ["https://example.com/records/123", "10.1000/xyz"]:
        res = runner.invoke(app, ["import", "zenodo", src, "data/x"])
        assert res.exit_code != 0
        assert "Source must be a Zenodo" in res.output
    # So is a destination outside the project
    for dest in ["../outside", "/"]:
        res = runner.invoke(
            app, ["import", "zenodo", "10.5281/zenodo.1", dest]
        )
        assert res.exit_code != 0
        assert "project" in res.output
    assert not os.path.exists("../outside")
    assert not record_paths
    # Records are linked as /records/ now, and small files go in Git
    res = runner.invoke(
        app,
        [
            "import",
            "zenodo",
            "https://zenodo.org/records/123",
            "data/a",
            "--name-like",
            "*.csv",
            "--kind",
            "dataset",
        ],
    )
    assert res.exit_code == 0, res.output
    assert record_paths[-1] == "/records/123"
    assert download_kwargs[-1]["timeout"]
    with open("data/a/a.csv", "rb") as f:
        assert f.read() == contents["a.csv"]
    assert not os.path.exists("data/a/b.txt")
    dataset = calkit.load_calkit_info()["datasets"][0]
    assert dataset["imported_from"] == {"doi": "10.5281/zenodo.124"}
    lock = calkit.provenance.read_import_locks()["data/a"]
    assert lock["record_id"] == 124
    assert lock["api_url"] == calkit.invenio.get_base_url("zenodo")
    assert lock["storage"] == "git"
    assert "data/a/a.csv" in calkit.git.get_repo().git.ls_files()
    # A download that doesn't match Zenodo's checksum isn't kept, nor are
    # the files before it, so the import can be run again
    res = runner.invoke(
        app,
        ["import", "zenodo", "10.5281/zenodo.123", "data/b"],
    )
    assert res.exit_code != 0
    assert "MD5" in res.output
    assert not os.path.exists("data/b")
    # Neither is anything from a failed request, and a folder that was
    # already there is left empty
    files = record["files"]
    record["files"] = [
        files[0],
        {"key": "c.txt", "links": {"self": "https://zenodo.example/down"}},
    ]
    os.makedirs("data/e")
    res = runner.invoke(
        app, ["import", "zenodo", "10.5281/zenodo.1", "data/e"]
    )
    assert res.exit_code != 0
    assert "Connection refused" in res.output
    assert os.listdir("data/e") == []
    # A file named to land outside the destination is refused before
    # anything is downloaded
    for key in ["../escape.txt", "/abs.txt", "..\\x.txt", "C:x.txt", "a//b"]:
        record["files"] = [
            files[0],
            {"key": key, "links": {"self": "https://zenodo.example/a.csv"}},
        ]
        n_downloads = len(download_kwargs)
        res = runner.invoke(
            app, ["import", "zenodo", "10.5281/zenodo.1", "data/u"]
        )
        assert res.exit_code != 0, key
        assert "Unsafe file name" in res.output
        assert len(download_kwargs) == n_downloads
        assert not os.path.exists("data/u")
    assert not os.path.exists("data/escape.txt")
    record["files"] = []
    res = runner.invoke(
        app, ["import", "zenodo", "10.5281/zenodo.1", "data/u"]
    )
    assert res.exit_code != 0
    assert "no public files" in res.output
    record["files"] = files
    # A symlink can't be rolled back, so it's refused before anything is
    # downloaded
    os.makedirs("data/real")
    os.symlink("real", "data/link")
    n_downloads = len(download_kwargs)
    res = runner.invoke(
        app, ["import", "zenodo", "10.5281/zenodo.123", "data/link"]
    )
    assert res.exit_code != 0
    assert "symbolic link" in res.output
    assert len(download_kwargs) == n_downloads
    assert os.listdir("data/real") == []
    os.remove("data/link")
    os.rmdir("data/real")
    # Large enough downloads go in DVC, even with a trailing slash, and
    # without committing, everything is still staged
    monkeypatch.setattr(calkit, "DVC_SIZE_THRESH_BYTES", 0)
    res = runner.invoke(
        app,
        [
            "import",
            "zenodo",
            "https://doi.org/10.5281/zenodo.123",
            "data/c/",
            "--name-like",
            "a.csv",
            "--kind",
            "dataset",
            "--no-commit",
        ],
    )
    assert res.exit_code == 0, res.output
    assert os.path.isfile("data/c.dvc")
    repo = calkit.git.get_repo()
    assert set(repo.git.diff("--staged", "--name-only").split()) == {
        "data/c.dvc",
        "data/.gitignore",
        "calkit.yaml",
        ".calkit/imports.json",
    }
    assert calkit.provenance.read_import_locks()["data/c"]["storage"] == "dvc"
    # Changes a parent .gitignore already had aren't swept into the
    # import's commit, which warns about them instead
    import git as gitpy

    repo.index.commit(
        "Import data/c",
        author=gitpy.Actor("Tester", "t@example.com"),
        committer=gitpy.Actor("Tester", "t@example.com"),
    )
    with open("data/.gitignore", "a") as f:
        f.write("# mine\n")
    res = runner.invoke(
        app,
        [
            "import",
            "zenodo",
            "10.5281/zenodo.123",
            "data/g",
            "--name-like",
            "a.csv",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "data/.gitignore" in res.output
    assert "already had changes" in res.output
    committed = repo.git.show("--stat", "--format=", "HEAD")
    assert "data/g.dvc" in committed
    assert "data/.gitignore" not in committed
    with open("data/.gitignore") as f:
        assert "# mine" in f.read()
    # DVC writes nothing when the root .gitignore already ignores the
    # destination, so only an existing parent .gitignore is staged
    with open(".gitignore", "a") as f:
        f.write("/other/h\n")
    res = runner.invoke(
        app,
        [
            "import",
            "zenodo",
            "10.5281/zenodo.123",
            "other/h",
            "--name-like",
            "a.csv",
            "--no-commit",
        ],
    )
    assert res.exit_code == 0, res.output
    assert not os.path.exists("other/.gitignore")
    assert "other/h.dvc" in repo.git.diff("--staged", "--name-only")


def test_import_and_update_a_path(tmp_dir):
    # Covers importing a file from a Git repo, refreshing it along its
    # 'ref' or the default branch, and the ways that can go wrong
    import json
    import os

    import git as gitpy

    import calkit

    def locked(path):
        # What the fetch resolved to lives in .calkit/imports.json, not in
        # calkit.yaml, which carries only what a person declared
        return calkit.provenance.read_import_locks()[path]

    def commit(repo, message):
        repo.git.add("-A")
        repo.index.commit(
            message,
            author=gitpy.Actor("Tester", "t@example.com"),
            committer=gitpy.Actor("Tester", "t@example.com"),
        )
        return repo.head.commit.hexsha

    # A repo that isn't a Calkit project, standing in for a shared setups
    # repo kept alongside several projects
    src = os.path.abspath("src-repo")
    os.makedirs(os.path.join(src, "setups"))
    src_repo = gitpy.Repo.init(src, initial_branch="main")
    with open(os.path.join(src, "setups", "setup.sh"), "w") as f:
        f.write("export FOO=1\n")
    first_rev = commit(src_repo, "init")
    subprocess.run(["calkit", "init"], check=True)
    subprocess.run(
        [
            "calkit",
            "import",
            "path",
            "setups/setup.sh",
            "scripts/setup.sh",
            "--git-repo",
            src,
            "--git-ref",
            "main",
        ],
        check=True,
    )
    with open("scripts/setup.sh") as f:
        assert f.read() == "export FOO=1\n"
    entries = calkit.load_calkit_info()["misc"]
    assert len(entries) == 1
    source = entries[0]["imported_from"]
    # A branch was named, so that is what calkit.yaml records -- the
    # commit it resolved to goes in the lock file
    assert "git_rev" not in source
    assert source["git_ref"] == "main"
    assert source["path"] == "setups/setup.sh"
    assert locked("scripts/setup.sh")["git_rev"] == first_rev
    # The lock says where it came from too, so it stands on its own
    assert {
        k: v for k, v in locked("scripts/setup.sh").items() if k != "fetched"
    } == {
        "source": {
            "kind": "git",
            "repo_url": src,
            "path": "setups/setup.sh",
            "ref": "main",
        },
        "git_rev": first_rev,
        "hash": locked("scripts/setup.sh")["hash"],
    }
    # Written source first, with its kind at the top, to read easily
    with open(".calkit/imports.json") as f:
        entry = json.load(f)["scripts/setup.sh"]
    assert list(entry) == ["source", "git_rev", "hash", "fetched"]
    assert list(entry["source"]) == ["kind", "repo_url", "path", "ref"]
    assert locked("scripts/setup.sh")["hash"].startswith("sha256:")
    # Importing over it again needs saying so
    res = subprocess.run(
        [
            "calkit",
            "import",
            "path",
            "setups/setup.sh",
            "scripts/setup.sh",
            "--git-repo",
            src,
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "already exists" in res.stdout + res.stderr
    # So does importing over a file nothing records
    with open("unrecorded.sh", "w") as f:
        f.write("mine\n")
    res = subprocess.run(
        [
            "calkit",
            "import",
            "path",
            "setups/setup.sh",
            "unrecorded.sh",
            "--git-repo",
            src,
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "already exists" in res.stdout + res.stderr
    with open("unrecorded.sh") as f:
        assert f.read() == "mine\n"
    # The source moves on, and the local copy is edited. Refreshing would
    # discard that edit, so it is refused until asked for twice -- the
    # checksum in the lock file is what makes the edit visible.
    with open(os.path.join(src, "setups", "setup.sh"), "w") as f:
        f.write("export FOO=2\n")
    second_rev = commit(src_repo, "update")
    with open("scripts/setup.sh", "a") as f:
        f.write("# local edit\n")
    res = subprocess.run(
        ["calkit", "sync", "import", "scripts/setup.sh"],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "has been edited since it was imported" in res.stdout + res.stderr
    with open("scripts/setup.sh") as f:
        assert "# local edit" in f.read()
    # Asked for explicitly, the source wins
    subprocess.run(
        ["calkit", "sync", "import", "scripts/setup.sh", "--force"],
        check=True,
    )
    with open("scripts/setup.sh") as f:
        assert f.read() == "export FOO=2\n"
    assert locked("scripts/setup.sh")["git_rev"] == second_rev
    # With no 'ref' recorded, refreshing takes the latest on the default
    # branch rather than re-reading the commit it last landed on
    ck_info = calkit.load_calkit_info()
    del ck_info["misc"][0]["imported_from"]["git_ref"]
    calkit.save_calkit_info(ck_info)
    with open(os.path.join(src, "setups", "setup.sh"), "w") as f:
        f.write("export FOO=3\n")
    third_rev = commit(src_repo, "third")
    subprocess.run(
        ["calkit", "sync", "import", "scripts/setup.sh", "--no-commit"],
        check=True,
    )
    with open("scripts/setup.sh") as f:
        assert f.read() == "export FOO=3\n"
    assert locked("scripts/setup.sh")["git_rev"] == third_rev
    # --git-ref changes what the entry follows, from now on rather than
    # just this once, so a later refresh stays on the tag
    src_repo.create_tag("v1", ref=second_rev)
    subprocess.run(
        [
            "calkit",
            "sync",
            "import",
            "scripts/setup.sh",
            "--git-ref",
            "v1",
            "--no-commit",
        ],
        check=True,
    )
    with open("scripts/setup.sh") as f:
        assert f.read() == "export FOO=2\n"
    source = calkit.load_calkit_info()["misc"][0]["imported_from"]
    assert source["git_ref"] == "v1"
    assert locked("scripts/setup.sh")["git_rev"] == second_rev
    subprocess.run(
        ["calkit", "sync", "import", "scripts/setup.sh", "--no-commit"],
        check=True,
    )
    with open("scripts/setup.sh") as f:
        assert f.read() == "export FOO=2\n"
    # Both commands touch only the file and calkit.yaml. Unrelated staged
    # work must not be swept into a commit claiming to be about the import,
    # and an unchanged file must not be called updated just because
    # something else happened to be staged.
    repo = calkit.git.get_repo()
    # Settle what the '--no-commit' refreshes above left staged, so the
    # only thing outstanding is the unrelated file
    repo.git.add("-A")
    repo.index.commit(
        "settle",
        author=gitpy.Actor("Tester", "t@example.com"),
        committer=gitpy.Actor("Tester", "t@example.com"),
    )
    with open("unrelated.txt", "w") as f:
        f.write("mine\n")
    repo.git.add("unrelated.txt")
    res = subprocess.run(
        ["calkit", "sync", "import", "scripts/setup.sh"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "already up-to-date" in res.stdout + res.stderr
    assert "unrelated.txt" in repo.git.diff("--cached", "--name-only")
    # And when there is something to commit, the unrelated file stays out
    with open(os.path.join(src, "setups", "setup.sh"), "w") as f:
        f.write("export FOO=4\n")
    commit(src_repo, "fourth")
    subprocess.run(
        [
            "calkit",
            "sync",
            "import",
            "scripts/setup.sh",
            "--git-ref",
            "main",
        ],
        check=True,
    )
    committed = repo.git.show("--stat", "--format=", "HEAD")
    assert "scripts/setup.sh" in committed
    assert "unrelated.txt" not in committed
    assert "unrelated.txt" in repo.git.diff("--cached", "--name-only")
    # A source that isn't a Git repo has no ref to follow
    ck_info = calkit.load_calkit_info()
    ck_info["misc"].append(
        {"path": "other.txt", "imported_from": {"url": "https://x.invalid/a"}}
    )
    calkit.save_calkit_info(ck_info)
    res = subprocess.run(
        ["calkit", "sync", "import", "other.txt", "--git-ref", "main"],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "not imported from a Git repo" in res.stdout + res.stderr
    # --kind chooses which list it lands in, and --overwrite moves an
    # entry out of whichever list it was in
    subprocess.run(
        [
            "calkit",
            "import",
            "path",
            "setups/setup.sh",
            "figures/f.sh",
            "--git-repo",
            src,
            "--kind",
            "figure",
        ],
        check=True,
    )
    ck_info = calkit.load_calkit_info()
    assert [e["path"] for e in ck_info["figures"]] == ["figures/f.sh"]
    assert "scripts/setup.sh" in [e["path"] for e in ck_info["misc"]]
    assert "figures/f.sh" not in [e["path"] for e in ck_info["misc"]]
    subprocess.run(
        [
            "calkit",
            "import",
            "path",
            "setups/setup.sh",
            "figures/f.sh",
            "--git-repo",
            src,
            "--kind",
            "misc",
            "--overwrite",
        ],
        check=True,
    )
    ck_info = calkit.load_calkit_info()
    assert "figures" not in ck_info or not ck_info["figures"]
    assert "figures/f.sh" in [e["path"] for e in ck_info["misc"]]
    # 'calkit list imports' walks every artifact kind, so an import shows
    # up whichever list it was recorded in, with its source described
    listed = subprocess.check_output(["calkit", "list", "imports"], text=True)
    assert "scripts/setup.sh" in listed
    assert "figures/f.sh" in listed
    assert "other.txt" in listed
    assert "https://x.invalid/a" in listed
    # A file that was never imported isn't an import
    assert "unrecorded.sh" not in listed
    as_json = json.loads(
        subprocess.check_output(
            ["calkit", "list", "imports", "--json"], text=True
        )
    )
    assert {e["path"] for e in as_json} == {
        "scripts/setup.sh",
        "figures/f.sh",
        "other.txt",
    }
    assert {e["kind"] for e in as_json} == {"misc"}
    # '--all' refreshes everything imported, whatever list it is in, in
    # one commit. An entry that can't be refreshed in place is reported and
    # skipped rather than stopping the rest, and the command exits non-zero
    # so a script notices.
    with open(os.path.join(src, "setups", "setup.sh"), "w") as f:
        f.write("export FOO=5\n")
    commit(src_repo, "fifth")
    ck_info = calkit.load_calkit_info()
    # Drop the URL entry added earlier, so the only source that can't be
    # reached is the one this block is about
    ck_info["misc"] = [e for e in ck_info["misc"] if e["path"] != "other.txt"]
    ck_info["misc"].append(
        {
            "path": "unreachable.sh",
            "imported_from": {
                "git": {
                    "git_repo_url": os.path.join(tmp_dir, "no-such-repo"),
                    "path": "a.sh",
                    "rev": "0123abc",
                }
            },
        }
    )
    calkit.save_calkit_info(ck_info)
    res = subprocess.run(
        ["calkit", "sync", "import", "--all"],
        capture_output=True,
        text=True,
    )
    combined = res.stdout + res.stderr
    assert res.returncode != 0
    assert "Skipped unreachable.sh" in combined
    # The reachable ones went through anyway
    with open("scripts/setup.sh") as f:
        assert f.read() == "export FOO=5\n"
    head = repo.git.show("--stat", "--format=%s", "HEAD")
    assert "imported objects from their sources" in head
    # The one that couldn't be fetched isn't in the commit
    assert "unreachable.sh" not in head
    ck_info = calkit.load_calkit_info()
    ck_info["misc"] = [
        e for e in ck_info["misc"] if e["path"] != "unreachable.sh"
    ]
    calkit.save_calkit_info(ck_info)
    # A path and --all say different things, and one ref can't mean the
    # same thing in several repos
    for args, msg in [
        (["scripts/setup.sh", "--all"], "not both"),
        (["--all", "--git-ref", "main"], "can't be combined with --all"),
        ([], "or --all to refresh every one"),
    ]:
        res = subprocess.run(
            ["calkit", "sync", "import"] + args,
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert msg in res.stdout + res.stderr, args
    # A kind whose entries can't say where they came from is refused, as
    # is one that isn't a kind at all
    for bad_kind in ["table", "widgets"]:
        res = subprocess.run(
            [
                "calkit",
                "import",
                "path",
                "setups/setup.sh",
                "x.sh",
                "--git-repo",
                src,
                "--kind",
                bad_kind,
            ],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "Invalid --kind" in res.stdout + res.stderr
    # Refreshing something nothing records
    res = subprocess.run(
        ["calkit", "sync", "import", "nope.txt"],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "Nothing recorded" in res.stdout + res.stderr


def test_import_figure_from_a_hub_project(tmp_dir, monkeypatch):
    import base64

    import git as gitpy
    from typer.testing import CliRunner

    import calkit
    from calkit.cli.main import app

    runner = CliRunner()
    calls = []

    def get(path, params=None, **kwargs):
        calls.append((path, params))
        ref = (params or {}).get("ref")
        return {
            "storage": "dvc" if "kept-in-dvc" in path else "git",
            "content": base64.b64encode(f"png at {ref}".encode()).decode(),
            "commit_sha": (ref or "head")[0] * 40,
            "calkit_object": {
                "kind": "figure",
                "path": "figures/a.png",
                "title": "Source title",
                "description": "Source description",
            },
        }

    monkeypatch.setenv("CALKIT_HUB", "https://calkit.io")
    monkeypatch.setattr(calkit.hub, "get", get)
    gitpy.Repo.init(".")
    with open("calkit.yaml", "w") as f:
        f.write("name: blog\n")
    # Linked as on the hub, pinned, and described as the source describes it
    res = runner.invoke(
        app,
        [
            "import",
            "figure",
            "calkit.io/o/p/figures/a.png",
            "figures/p/a.png",
            "--git-ref",
            "b1",
            "--no-commit",
        ],
    )
    assert res.exit_code == 0, res.output
    assert calls[-1] == ("/projects/o/p/contents/figures/a.png", {"ref": "b1"})
    with open("figures/p/a.png") as f:
        assert f.read() == "png at b1"
    entry = calkit.load_calkit_info()["figures"][0]
    assert entry["title"] == "Source title"
    assert entry["description"] == "Source description"
    assert entry["imported_from"] == {
        "project": "o/p",
        "path": "figures/a.png",
        "git_ref": "b1",
    }
    locks = calkit.provenance.read_import_locks()
    assert locks["figures/p/a.png"]["git_rev"] == "b" * 40
    # A title given here wins, and with no ref the commit is still locked
    res = runner.invoke(
        app,
        [
            "import",
            "figure",
            "o/p/figures/a.png",
            "figures/p/b.png",
            "--title",
            "Mine",
            "--no-commit",
        ],
    )
    assert res.exit_code == 0, res.output
    entry = calkit.load_calkit_info()["figures"][1]
    assert entry["title"] == "Mine"
    assert "git_ref" not in entry["imported_from"]
    locks = calkit.provenance.read_import_locks()
    assert locks["figures/p/b.png"]["git_rev"] == "h" * 40
    # Moving a project import to another ref is recorded for later refreshes
    res = runner.invoke(
        app,
        [
            "sync",
            "import",
            "figures/p/a.png",
            "--git-ref",
            "c2",
            "--no-commit",
        ],
    )
    assert res.exit_code == 0, res.output
    with open("figures/p/a.png") as f:
        assert f.read() == "png at c2"
    entry = calkit.load_calkit_info()["figures"][0]
    assert entry["imported_from"]["git_ref"] == "c2"
    locks = calkit.provenance.read_import_locks()
    assert locks["figures/p/a.png"]["git_rev"] == "c" * 40
    # Status says where each import stands, but only when asked, since it
    # has to ask each source
    import json

    res = runner.invoke(app, ["status", "-c", "imports", "--json"])
    assert res.exit_code == 0, res.output
    statuses = {
        s["path"]: s["status"] for s in json.loads(res.output)["imports"]
    }
    # Each source is still at the commit it was fetched at
    assert statuses == {
        "figures/p/a.png": "up-to-date",
        "figures/p/b.png": "up-to-date",
    }
    res = runner.invoke(app, ["status", "-c", "imports"])
    assert res.exit_code == 0, res.output
    assert "figures/p/a.png: up to date, from o/p/figures/a.png" in res.output
    res = runner.invoke(app, ["status", "-c", "git", "--json"])
    assert "imports" not in json.loads(res.output)
    # A figure the source keeps in DVC is still copied and committed where
    # there's no DVC repo to import it with, e.g., a blog's repo
    res = runner.invoke(
        app,
        [
            "import",
            "figure",
            "o/p/figures/kept-in-dvc.png",
            "figures/p/c.png",
            "--no-commit",
        ],
    )
    assert res.exit_code == 0, res.output
    with open("figures/p/c.png") as f:
        assert f.read() == "png at None"
    assert not os.path.exists("figures/p/c.png.dvc")
    assert "figures/p/c.png" in gitpy.Repo(".").git.ls_files().split("\n")


def _write(path, text):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def _read(path):
    with open(path) as f:
        return f.read()


def _commit(repo, message):
    import git as gitpy

    actor = gitpy.Actor("Tester", "t@example.com")
    repo.git.add("-A")
    repo.index.commit(message, author=actor, committer=actor)
    return repo.head.commit.hexsha


def _run_source_pipeline(src_repo, text):
    # Recorded in the dvc.lock beside the pipeline, as running it would
    from calkit.dvc import run_dvc_command

    src = str(src_repo.working_dir)
    _write(os.path.join(src, "sub", "out", "result.txt"), text)
    assert (
        run_dvc_command(["commit", "-q", "-f", "sub/dvc.yaml"], cwd=src) == 0
    )
    rev = _commit(src_repo, "run pipeline")
    assert run_dvc_command(["push", "-q"], cwd=src) == 0
    return rev


def _make_dvc_source(src):
    # A repo with a file tracked by its own .dvc file, a pipeline in a
    # folder whose output is only recorded in that folder's dvc.lock, and a
    # file in Git, with its data in a DVC remote, and the pipeline run
    # further on a 'dev' branch
    import git as gitpy

    from calkit.dvc import run_dvc_command

    remote = src + "-remote"
    os.makedirs(remote)
    os.makedirs(src)
    src_repo = gitpy.Repo.init(src, initial_branch="main")
    assert run_dvc_command(["init", "-q"], cwd=src) == 0
    run_dvc_command(["remote", "add", "-q", "-d", "local", remote], cwd=src)
    _write(os.path.join(src, "small.json"), '{"a": 1}\n')
    _write(os.path.join(src, "data", "raw.csv"), "a,b\n1,2\n")
    assert run_dvc_command(["add", "-q", "data/raw.csv"], cwd=src) == 0
    _write(
        os.path.join(src, "sub", "dvc.yaml"),
        "stages:\n  make:\n    cmd: echo\n    outs:\n      - out/result.txt\n",
    )
    main_rev = _run_source_pipeline(src_repo, "v1\n")
    src_repo.git.checkout("-b", "dev")
    dev_rev = _run_source_pipeline(src_repo, "v2\n")
    src_repo.git.checkout("main")
    assert run_dvc_command(["checkout", "-q"], cwd=src) == 0
    return src_repo, main_rev, dev_rev


def _init_project(path):
    import git as gitpy
    from typer.testing import CliRunner

    from calkit.cli.main import app

    os.makedirs(path)
    os.chdir(path)
    repo = gitpy.Repo.init(".", initial_branch="main")
    with repo.config_writer() as config:
        config.set_value("user", "name", "Tester")
        config.set_value("user", "email", "t@example.com")
    assert CliRunner().invoke(app, ["init"]).exit_code == 0
    _commit(repo, "init")
    return repo


def test_import_path_kept_in_dvc(tmp_dir, monkeypatch):
    # Covers importing what a repo keeps in DVC, as a .dvc file or as a
    # pipeline's output, refreshing it, and pulling it in another clone
    import git as gitpy
    from typer.testing import CliRunner

    import calkit
    from calkit.cli.main import app
    from calkit.dvc import read_repo_import, run_dvc_command

    runner = CliRunner()
    commit, write, read = _commit, _write, _read

    def invoke(*args):
        return runner.invoke(app, list(args))

    def locked(path):
        return calkit.provenance.read_import_locks()[path]

    src = os.path.abspath("src-repo")
    src_repo, main_rev, dev_rev = _make_dvc_source(src)
    monkeypatch.chdir(".")
    repo = _init_project("project")
    # A file with its own .dvc file, from the default branch
    res = invoke(
        "import",
        "path",
        "data/raw.csv",
        "data/src/raw.csv",
        "--git-repo",
        src,
        "--kind",
        "dataset",
    )
    assert res.exit_code == 0, res.output
    assert "with DVC" in res.output
    assert read("data/src/raw.csv") == "a,b\n1,2\n"
    # Tracked by DVC as an import, and not committed to Git
    imported = read_repo_import("data/src/raw.csv")
    assert imported is not None
    assert imported["url"] == src
    assert imported["path"] == "data/raw.csv"
    assert imported["rev"] is None
    assert imported["rev_lock"] == main_rev
    tracked = repo.git.ls_files().split("\n")
    assert "data/src/raw.csv" not in tracked
    assert "data/src/raw.csv.dvc" in tracked
    assert "data/src/.gitignore" in tracked
    assert not repo.git.status("--porcelain")
    # Recorded like any other import
    entry = calkit.load_calkit_info()["datasets"][0]
    assert entry == {
        "path": "data/src/raw.csv",
        "imported_from": {"git_repo_url": src, "path": "data/raw.csv"},
    }
    lock = locked("data/src/raw.csv")
    assert lock["source"] == {
        "kind": "git",
        "repo_url": src,
        "path": "data/raw.csv",
    }
    assert lock["git_rev"] == main_rev
    assert lock["hash"] == f"md5:{imported['md5']}"
    assert lock["fetched"]
    # A pipeline output recorded in a dvc.lock in a folder, on a branch
    # that isn't the default
    res = invoke(
        "import",
        "path",
        "sub/out/result.txt",
        "data/src/result.txt",
        "--git-repo",
        src,
        "--git-ref",
        "dev",
    )
    assert res.exit_code == 0, res.output
    assert read("data/src/result.txt") == "v2\n"
    imported = read_repo_import("data/src/result.txt")
    assert imported is not None
    assert imported["rev"] == "dev"
    assert imported["rev_lock"] == dev_rev
    entry = calkit.load_calkit_info()["misc"][0]
    assert entry["imported_from"] == {
        "git_repo_url": src,
        "path": "sub/out/result.txt",
        "git_ref": "dev",
    }
    assert locked("data/src/result.txt")["git_rev"] == dev_rev
    # A file the same repo keeps in Git is still committed here
    res = invoke("import", "path", "small.json", "--git-repo", src)
    assert res.exit_code == 0, res.output
    assert "small.json" in repo.git.ls_files().split("\n")
    assert not os.path.exists("small.json.dvc")
    assert locked("small.json")["hash"].startswith("sha256:")
    # A folder holding some of each is imported with DVC, which has it all
    res = invoke("import", "path", "sub", "data/src/sub", "--git-repo", src)
    assert res.exit_code == 0, res.output
    assert read("data/src/sub/out/result.txt") == "v1\n"
    assert os.path.isfile("data/src/sub.dvc")
    # One whose data isn't here, e.g., not pulled yet, is still in the way
    os.remove("data/src/raw.csv")
    res = invoke(
        "import", "path", "data/raw.csv", "data/src/raw.csv", "--git-repo", src
    )
    assert res.exit_code != 0
    assert "already exists" in res.output
    assert run_dvc_command(["checkout", "-q", "data/src/raw.csv.dvc"]) == 0
    # Nothing was stored again in this project's remote, and another clone
    # pulls it from the source's
    own_remote = os.path.abspath("../own-remote")
    os.makedirs(own_remote)
    run_dvc_command(["remote", "add", "-q", "-d", "own", own_remote])
    commit(repo, "add remote")
    assert run_dvc_command(["push", "-q"]) == 0
    assert not [f for _, _, files in os.walk(own_remote) for f in files]
    clone = os.path.abspath("../clone")
    gitpy.Repo.clone_from(os.getcwd(), clone)
    assert run_dvc_command(["pull", "-q"], cwd=clone) == 0
    assert read(os.path.join(clone, "data", "src", "raw.csv")) == "a,b\n1,2\n"
    assert read(os.path.join(clone, "data", "src", "result.txt")) == "v2\n"
    # The source's pipeline is run again, and a refresh brings that in,
    # committing only what records it
    src_repo.git.checkout("dev")
    new_rev = _run_source_pipeline(src_repo, "v3\n")
    src_repo.git.checkout("main")
    assert run_dvc_command(["checkout", "-q"], cwd=src) == 0
    res = invoke("status", "-c", "imports")
    assert "data/src/result.txt: source has moved on" in res.output
    res = invoke("sync", "import", "data/src/result.txt")
    assert res.exit_code == 0, res.output
    assert "Updated data/src/result.txt" in res.output
    assert read("data/src/result.txt") == "v3\n"
    assert locked("data/src/result.txt")["git_rev"] == new_rev
    imported = read_repo_import("data/src/result.txt")
    assert imported is not None
    assert imported["rev_lock"] == new_rev
    assert locked("data/src/result.txt")["hash"] == f"md5:{imported['md5']}"
    assert sorted(repo.git.show("--name-only", "--format=").split("\n")) == [
        ".calkit/imports.json",
        "data/src/result.txt.dvc",
    ]
    assert not repo.git.status("--porcelain")
    # Refreshing again changes nothing
    res = invoke("sync", "import", "data/src/result.txt")
    assert res.exit_code == 0, res.output
    assert "already up-to-date" in res.output
    # A local edit isn't silently overwritten
    write("data/src/raw.csv", "a,b\n1,2\n3,4\n")
    res = invoke("status", "-c", "imports")
    assert "data/src/raw.csv: edited since imported" in res.output
    res = invoke("sync", "import", "data/src/raw.csv")
    assert res.exit_code != 0
    assert "has been edited since it was imported" in res.output
    assert read("data/src/raw.csv") == "a,b\n1,2\n3,4\n"
    res = invoke("sync", "import", "--all")
    assert res.exit_code != 0
    assert "Skipped data/src/raw.csv" in res.output
    res = invoke("sync", "import", "data/src/raw.csv", "--force")
    assert res.exit_code == 0, res.output
    assert read("data/src/raw.csv") == "a,b\n1,2\n"
    res = invoke("sync", "import", "--all")
    assert res.exit_code == 0, res.output
    # Following another ref is recorded in calkit.yaml and the .dvc file
    res = invoke("sync", "import", "data/src/sub", "--git-ref", "dev")
    assert res.exit_code == 0, res.output
    assert read("data/src/sub/out/result.txt") == "v3\n"
    imported = read_repo_import("data/src/sub")
    assert imported is not None
    assert imported["rev"] == "dev"
    entries = calkit.load_calkit_info()["misc"]
    entry = next(e for e in entries if e["path"] == "data/src/sub")
    assert entry["imported_from"]["git_ref"] == "dev"
    # What 'dvc import' brought in with no record in calkit.yaml is
    # refreshed by its path too, changing only its .dvc file
    assert (
        run_dvc_command(
            ["import", "-q", src, "sub/out/result.txt", "-o", "bare.txt"]
        )
        == 0
    )
    commit(repo, "import with dvc")
    assert read("bare.txt") == "v1\n"
    res = invoke("sync", "import", "bare.txt", "--git-ref", "dev")
    assert res.exit_code == 0, res.output
    assert read("bare.txt") == "v3\n"
    assert repo.git.show("--name-only", "--format=") == "bare.txt.dvc"
    assert "bare.txt" not in calkit.provenance.read_import_locks()
    assert (
        calkit.provenance.find_artifact(calkit.load_calkit_info(), "bare.txt")
        is None
    )


def test_import_path_records_no_transport(tmp_dir, monkeypatch):
    # Covers recording a repo's address without how the importer signed in,
    # reading it over whichever form works, entries recorded over SSH by
    # earlier versions, and a hub project whose data is kept in DVC
    import base64
    import json

    from typer.testing import CliRunner

    import calkit
    from calkit.cli.main import app
    from calkit.dvc import read_repo_import, run_dvc_command

    runner = CliRunner()
    read = _read

    def invoke(*args):
        return runner.invoke(app, list(args))

    def locked(path):
        return calkit.provenance.read_import_locks()[path]

    src = os.path.abspath("src-repo")
    src_repo, main_rev, dev_rev = _make_dvc_source(src)
    # Stands in for a repo on GitHub that this machine reads one way, which
    # is neither of the ways its address is written
    asked = []
    reachable = True

    def get_reachable_url(url, wdir=None):
        asked.append(url)
        if "github.com" in url and reachable:
            # As a path, since DVC can't fetch from a file URL on Windows
            return src
        return None if "github.com" in url else url

    monkeypatch.setattr(calkit.git, "get_reachable_url", get_reachable_url)
    monkeypatch.chdir(".")
    repo = _init_project("project")
    https = "https://github.com/calkit-test/no-transport.git"
    ssh = "git@github.com:calkit-test/no-transport.git"
    # Given over SSH, a pipeline output kept in DVC is recorded over HTTPS
    # everywhere, including in the .dvc file DVC reads to pull it
    res = invoke(
        "import",
        "path",
        f"{ssh.removesuffix('.git')}/sub/out/result.txt",
        "data/result.txt",
        "--git-ref",
        "dev",
    )
    assert res.exit_code == 0, res.output
    assert read("data/result.txt") == "v2\n"
    entry = calkit.load_calkit_info()["misc"][0]
    assert entry["imported_from"] == {
        "git_repo_url": https,
        "path": "sub/out/result.txt",
        "git_ref": "dev",
    }
    assert locked("data/result.txt")["source"]["repo_url"] == https
    assert locked("data/result.txt")["git_rev"] == dev_rev
    imported = read_repo_import("data/result.txt")
    assert imported is not None
    assert imported["url"] == https
    # Calkit's own clone was of what was typed, and DVC's of what's recorded
    assert asked[0] == ssh
    assert https in asked
    assert "git@" not in read("calkit.yaml") + read(".calkit/imports.json")
    # So is a file kept in Git
    res = invoke("import", "path", "small.json", "--git-repo", ssh)
    assert res.exit_code == 0, res.output
    entry = calkit.load_calkit_info()["misc"][1]
    assert entry["imported_from"]["git_repo_url"] == https
    assert locked("small.json")["source"]["repo_url"] == https
    # Another clone pulls it, whichever way its machine reads the repo
    clone = os.path.abspath("../clone")
    repo.git.clone(os.getcwd(), clone)
    assert run_dvc_command(["pull", "-q"], cwd=clone) == 0
    assert read(os.path.join(clone, "data", "result.txt")) == "v2\n"
    # An entry an earlier version recorded over SSH, with a .dvc file made
    # by 'dvc import' over SSH, still matches its lock, and is refreshed
    # without either being rewritten
    for path in ["calkit.yaml", ".calkit/imports.json", "data/result.txt.dvc"]:
        _write(path, read(path).replace(https, ssh))
    _commit(repo, "as recorded before")
    res = invoke("status", "-c", "imports", "--json")
    assert res.exit_code == 0, res.output
    statuses = {
        s["path"]: s["status"] for s in json.loads(res.output)["imports"]
    }
    assert statuses == {
        "data/result.txt": "up-to-date",
        "small.json": "up-to-date",
    }
    src_repo.git.checkout("dev")
    new_rev = _run_source_pipeline(src_repo, "v3\n")
    src_repo.git.checkout("main")
    res = invoke("sync", "import", "--all")
    assert res.exit_code == 0, res.output
    assert read("data/result.txt") == "v3\n"
    assert locked("data/result.txt")["git_rev"] == new_rev
    entries = calkit.load_calkit_info()["misc"]
    assert [e["imported_from"]["git_repo_url"] for e in entries] == [ssh, ssh]
    imported = read_repo_import("data/result.txt")
    assert imported is not None
    assert imported["url"] == ssh
    assert imported["rev_lock"] == new_rev
    res = invoke("status", "-c", "imports", "--json")
    assert {s["status"] for s in json.loads(res.output)["imports"]} == {
        "up-to-date"
    }
    # A host that isn't known to serve both is recorded as given
    res = invoke(
        "import",
        "path",
        "small.json",
        "other.json",
        "--git-repo",
        "git@git.example.com:owner/repo.git",
    )
    assert res.exit_code != 0
    assert "git@git.example.com:owner/repo.git" in res.output
    # A hub project's data kept in DVC is imported with DVC from the repo
    # behind it, whether the hub says so or can't find the path at all,
    # e.g., an output of a pipeline in a folder of the repo
    project_repo_url = "https://github.com/calkit-test/no-transport-project"
    hub_calls = []
    hub_file = {
        "md5": "0" * 32,
        "commit_sha": main_rev,
        "content": base64.b64encode(b"a,b\n9,9\n").decode(),
    }

    def hub_get(path, params=None, **kwargs):
        hub_calls.append((path, params))
        if path == "/projects/o/p":
            return {"git_repo_url": project_repo_url}
        if path == "/projects/o/p/contents/data/raw.csv":
            return {
                "storage": "dvc",
                "url": "https://example.com/a-download-link",
                "calkit_object": {"title": "Raw data"},
                **hub_file,
            }
        raise RuntimeError(f"404: {path} does not exist")

    monkeypatch.setenv("CALKIT_HUB", "https://calkit.io")
    monkeypatch.setattr(calkit.hub, "get", hub_get)
    res = invoke("import", "path", "o/p/data/raw.csv", "--kind", "dataset")
    assert res.exit_code == 0, res.output
    res = invoke(
        "import",
        "path",
        "o/p/sub/out/result.txt",
        "data/project-result.txt",
        "--git-ref",
        "dev",
    )
    assert res.exit_code == 0, res.output
    assert read("data/raw.csv") == "a,b\n1,2\n"
    assert read("data/project-result.txt") == "v3\n"
    tracked = repo.git.ls_files().split("\n")
    assert "data/raw.csv.dvc" in tracked
    assert "data/raw.csv" not in tracked
    assert "data/project-result.txt.dvc" in tracked
    entry = calkit.load_calkit_info()["datasets"][0]
    assert entry == {
        "path": "data/raw.csv",
        "title": "Raw data",
        "imported_from": {"project": "o/p", "path": "data/raw.csv"},
    }
    lock = locked("data/project-result.txt")
    assert lock["source"] == {
        "kind": "calkit",
        "hub": "https://calkit.io",
        "project": "o/p",
        "path": "sub/out/result.txt",
        "git_repo_url": project_repo_url,
        "git_ref": "dev",
    }
    assert lock["git_rev"] == new_rev
    for path in ["data/raw.csv", "data/project-result.txt"]:
        imported = read_repo_import(path)
        assert imported is not None
        assert imported["url"] == project_repo_url
        assert locked(path)["hash"] == f"md5:{imported['md5']}"
    # Refreshed from the repo, and checked against it where the hub can't
    hub_calls.clear()
    res = invoke("sync", "import", "data/project-result.txt")
    assert res.exit_code == 0, res.output
    assert "already up-to-date" in res.output
    assert not [c for c in hub_calls if "/contents/" in c[0]]
    res = invoke("status", "-c", "imports", "--json")
    statuses = {
        s["path"]: s["status"] for s in json.loads(res.output)["imports"]
    }
    assert statuses["data/project-result.txt"] == "up-to-date"
    assert statuses["data/raw.csv"] == "up-to-date"
    # At a later commit, the hub's hash for the file says if it changed
    hub_file["commit_sha"] = "f" * 40
    for md5, status in [
        (locked("data/raw.csv")["hash"].removeprefix("md5:"), "up-to-date"),
        ("0" * 32, "update-available"),
    ]:
        hub_file["md5"] = md5
        res = invoke("status", "-c", "imports", "--json")
        statuses = {
            s["path"]: s["status"] for s in json.loads(res.output)["imports"]
        }
        assert statuses["data/raw.csv"] == status
    # A copy an earlier version committed to Git stays there when
    # refreshed, rather than being moved into DVC
    _write("data/committed.csv", "a,b\n0,0\n")
    ck_info = calkit.load_calkit_info()
    ck_info["datasets"].append(
        {
            "path": "data/committed.csv",
            "imported_from": {"project": "o/p", "path": "data/raw.csv"},
        }
    )
    calkit.save_calkit_info(ck_info)
    _commit(repo, "as imported before")
    res = invoke("sync", "import", "data/committed.csv")
    assert res.exit_code == 0, res.output
    assert read("data/committed.csv") == "a,b\n9,9\n"
    assert not os.path.exists("data/committed.csv.dvc")
    assert "data/committed.csv" in repo.git.ls_files().split("\n")
    assert locked("data/committed.csv")["hash"].startswith("sha256:")
    # What the hub can't find isn't looked for in a repo that Git would
    # have to ask how to sign in to
    reachable = False
    res = invoke("import", "path", "o/p/not/there.csv")
    assert res.exit_code != 0
    assert "Failed to fetch not/there.csv from o/p: 404" in res.output
    # 'calkit import dataset' only takes what a project declares
    res = invoke("import", "dataset", "o/p/sub/out/result.txt")
    assert res.exit_code != 0
    assert "calkit import path" in res.output

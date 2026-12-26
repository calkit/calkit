"""Tests for ``calkit.provenance``."""

import pytest


def test_source_from_location():
    # Covers GitHub and GitLab file links with and without a revision,
    # explicit refs, DOIs however written, plain URLs, and Calkit project
    # paths
    from calkit.provenance import default_dest_path, source_from_location

    gh = "https://github.com/someone/repo.git"
    # Written out by hand, with no revision: the default branch is what
    # gets fetched, now and on every refresh
    assert source_from_location(
        "https://github.com/someone/repo/path/to/file"
    ) == {"git_repo_url": gh, "path": "path/to/file"}
    assert source_from_location(
        "https://github.com/someone/repo/blob/main/path/to/file"
    ) == {"git_repo_url": gh, "path": "path/to/file", "git_ref": "main"}
    # A commit is a thing to follow that happens never to move, so it is
    # recorded the same way, and refreshing the import stays on it
    sha = "0123456789abcdef0123456789abcdef01234567"
    assert source_from_location(
        f"https://github.com/someone/repo/blob/{sha}/a.sh"
    ) == {"git_repo_url": gh, "path": "a.sh", "git_ref": sha}
    assert source_from_location(
        "https://raw.githubusercontent.com/someone/repo/main/a/b.sh"
    ) == {"git_repo_url": gh, "path": "a/b.sh", "git_ref": "main"}
    assert source_from_location(
        "https://raw.githubusercontent.com/someone/repo/refs/heads/dev/a.sh"
    ) == {"git_repo_url": gh, "path": "a.sh", "git_ref": "dev"}
    assert source_from_location(
        "https://gitlab.com/grp/sub/repo/-/blob/v1.2/a/b.sh"
    ) == {
        "git_repo_url": "https://gitlab.com/grp/sub/repo.git",
        "path": "a/b.sh",
        "git_ref": "v1.2",
    }
    # An explicit ref wins over whatever the URL said
    assert source_from_location(
        f"https://github.com/someone/repo/blob/{sha}/a.sh", ref="main"
    ) == {"git_repo_url": gh, "path": "a.sh", "git_ref": "main"}
    # A branch name can contain slashes, and the URL doesn't say where it
    # ends; an explicit ref settles it
    assert source_from_location(
        "https://github.com/someone/repo/blob/feature/foo/scripts/a.sh"
    ) == {
        "git_repo_url": gh,
        "path": "foo/scripts/a.sh",
        "git_ref": "feature",
    }
    assert source_from_location(
        "https://github.com/someone/repo/blob/feature/foo/scripts/a.sh",
        ref="feature/foo",
    ) == {
        "git_repo_url": gh,
        "path": "scripts/a.sh",
        "git_ref": "feature/foo",
    }
    # A browser writes a space as '%20', but the checkout doesn't
    assert source_from_location(
        "https://github.com/someone/repo/blob/main/a%20b.csv"
    ) == {"git_repo_url": gh, "path": "a b.csv", "git_ref": "main"}
    # A DOI resolves to a landing page, so recognizing it is what stops
    # the HTML from being saved and called the data
    for written in [
        "10.5281/zenodo.18038227",
        "doi:10.5281/zenodo.18038227",
        "https://doi.org/10.5281/zenodo.18038227",
        "https://dx.doi.org/10.5281/zenodo.18038227",
        "https://www.doi.org/10.5281/zenodo.18038227",
        "doi: 10.5281/zenodo.18038227",
    ]:
        assert source_from_location(written) == {
            "doi": "10.5281/zenodo.18038227"
        }
    # Any other host is just an address to download from
    assert source_from_location("https://example.com/thing.csv") == {
        "url": "https://example.com/thing.csv"
    }
    # A repo's front page names no file, so there is nothing to import
    assert source_from_location("https://github.com/someone/repo") == {
        "url": "https://github.com/someone/repo"
    }
    assert source_from_location("someone/some-project/scripts/setup.sh") == {
        "project": "someone/some-project",
        "path": "scripts/setup.sh",
    }
    with pytest.raises(ValueError, match="Cannot tell where"):
        source_from_location("just-a-name")
    # A ref given for a project is what it follows
    assert source_from_location("o/p/figures/a.png", ref="v1") == {
        "project": "o/p",
        "path": "figures/a.png",
        "git_ref": "v1",
    }
    # Where each lands with no destination given
    assert (
        default_dest_path(source_from_location("https://x.org/a/b.csv"))
        == "b.csv"
    )
    assert (
        default_dest_path(
            source_from_location("https://github.com/o/r/blob/main/a/b.sh")
        )
        == "b.sh"
    )
    assert (
        default_dest_path(source_from_location("o/p/scripts/setup.sh"))
        == "scripts/setup.sh"
    )


def test_project_sources_from_hub_links(monkeypatch):
    from calkit.provenance import source_from_location

    monkeypatch.setenv("CALKIT_HUB", "https://calkit.io")
    # Written short, with or without a scheme
    for written in [
        "calkit.io/o/p/figures/a.png",
        "https://calkit.io/o/p/figures/a.png",
    ]:
        assert source_from_location(written) == {
            "project": "o/p",
            "path": "figures/a.png",
        }, written
    # As a file's page on the hub shows it, ref and all, which an explicit
    # ref overrides
    page = "https://calkit.io/o/p/files?path=figures/a.png&ref=abc1234"
    assert source_from_location(page) == {
        "project": "o/p",
        "path": "figures/a.png",
        "git_ref": "abc1234",
    }
    assert source_from_location(page, ref="v2")["git_ref"] == "v2"
    assert source_from_location("calkit.io/o/p/a.png", ref="v2") == {
        "project": "o/p",
        "path": "a.png",
        "git_ref": "v2",
    }
    # A link that names no file
    for written in ["calkit.io/o/p", "https://calkit.io/o/p/files"]:
        with pytest.raises(ValueError, match="not a file in it"):
            source_from_location(written)
    with pytest.raises(ValueError, match="doesn't name a project"):
        source_from_location("https://calkit.io/o")
    # Another built-in hub would be fetched from this one
    with pytest.raises(ValueError, match="this project uses the hub"):
        source_from_location("staging.calkit.io/o/p/a.png")
    # Anything else is read as it was before
    assert source_from_location("https://example.com/o/p/a.png") == {
        "url": "https://example.com/o/p/a.png"
    }
    # A self-hosted hub's links are read the same way
    monkeypatch.setenv("CALKIT_HUB", "https://hub.example.edu")
    assert source_from_location("hub.example.edu/o/p/a.png") == {
        "project": "o/p",
        "path": "a.png",
    }


def test_source_from_ssh_clone_urls():
    # A clone URL is the most natural thing to paste, so it's recognized as
    # the Git source it is. Before, 'git@github.com:o/r/a.sh' fell through
    # to the Calkit-project reading and was sent to the hub as a project
    # named 'git@github.com:o/r'.
    from calkit.provenance import source_from_location

    assert source_from_location("git@github.com:sup/lol/my-thing") == {
        "git_repo_url": "git@github.com:sup/lol.git",
        "path": "my-thing",
    }
    # A '.git' suffix is the same repo, and a ref is attached when given
    assert source_from_location(
        "git@github.com:sup/lol.git", ref="branch"
    ) == {
        "git_repo_url": "git@github.com:sup/lol.git",
        "git_ref": "branch",
    }
    assert source_from_location("ssh://git@github.com/sup/lol/a/b.sh") == {
        "git_repo_url": "ssh://git@github.com/sup/lol.git",
        "path": "a/b.sh",
    }
    assert source_from_location("git://example.com/sup/lol/a.sh") == {
        "git_repo_url": "git://example.com/sup/lol.git",
        "path": "a.sh",
    }
    # A Calkit project path is still one, not a host with a colon missing
    assert source_from_location("someone/some-project/scripts/x.sh") == {
        "project": "someone/some-project",
        "path": "scripts/x.sh",
    }
    # A relative path that happens to contain a colon isn't a clone URL:
    # the host has to look like one
    with pytest.raises(ValueError, match="Cannot tell where"):
        source_from_location("notes:todo")


def test_zenodo_record_urls_are_read_as_dois():
    # A link to a Zenodo record is that record, not a file. Reading it as a
    # plain URL would download the landing page and save the HTML as the
    # data, which is the mistake the DOI handling exists to prevent -- so
    # both spellings of the same record have to reach it.
    from calkit.provenance import source_from_location

    doi = {"doi": "10.5281/zenodo.18038227"}
    for url in [
        "https://zenodo.org/records/18038227",
        "https://zenodo.org/record/18038227",
        "http://zenodo.org/records/18038227",
        "https://www.zenodo.org/records/18038227",
        "https://zenodo.org/records/18038227/files/data.csv",
        "https://zenodo.org/records/18038227?preview=1",
        "zenodo.org/record/18038227",
        # Links to all versions, which redirect to the latest
        "https://zenodo.org/doi/10.5281/zenodo.18038227",
    ]:
        assert source_from_location(url) == doi, url
    # A record ID is all digits
    assert source_from_location("https://zenodo.org/records/123abc") == {
        "url": "https://zenodo.org/records/123abc"
    }
    # Written as a DOI it already worked, and still does
    assert source_from_location("https://doi.org/10.5281/zenodo.18038227") == (
        doi
    )
    # Anything else on the host is still just a URL
    assert source_from_location("https://zenodo.org/communities/x") == {
        "url": "https://zenodo.org/communities/x"
    }


def test_fetch_rejects_doi():
    from calkit.provenance import fetch

    with pytest.raises(ValueError, match="calkit import zenodo"):
        fetch({"doi": "10.5281/zenodo.1"}, dest_path="x")


def test_fetch_from_a_project_records_its_commit(tmp_dir, monkeypatch):
    import base64

    import calkit
    from calkit.provenance import fetch

    calls = []
    response: dict = {
        "content": base64.b64encode(b"png bytes").decode(),
        "commit_sha": "a" * 40,
        "calkit_object": {
            "kind": "figure",
            "path": "figures/a.png",
            "title": "A figure",
        },
    }

    def get(path, params=None, **kwargs):
        calls.append((path, params))
        if path == "/projects/o/p":
            return {"git_repo_url": "https://github.com/o/p"}
        return response

    monkeypatch.setattr(calkit.hub, "get", get)
    monkeypatch.setenv("CALKIT_HUB", "https://calkit.io")
    # A ref is asked for, and the commit it resolved to is recorded
    entry: dict = {}
    source, lock = fetch(
        {"project": "o/p", "path": "figures/a.png", "git_ref": "v1"},
        dest_path="figs/a.png",
        source_entry=entry,
    )
    assert calls[-1] == ("/projects/o/p/contents/figures/a.png", {"ref": "v1"})
    with open("figs/a.png", "rb") as f:
        assert f.read() == b"png bytes"
    assert source["git_ref"] == "v1"
    assert lock["git_rev"] == "a" * 40
    assert lock["hash"].startswith("sha256:")
    # The lock says where it came from too, including the hub and the repo
    # behind the project, so it stands on its own
    assert {k: v for k, v in lock.items() if k not in ("hash", "fetched")} == {
        "source": {
            "kind": "calkit",
            "hub": "https://calkit.io",
            "project": "o/p",
            "path": "figures/a.png",
            "git_repo_url": "https://github.com/o/p",
            "git_ref": "v1",
        },
        "git_rev": "a" * 40,
    }
    assert entry["title"] == "A figure"
    # With no ref, the default branch is read, and still pinned in the lock
    _, lock = fetch({"project": "o/p", "path": "figures/a.png"}, "b.png")
    assert calls[-1] == ("/projects/o/p/contents/figures/a.png", None)
    assert lock["git_rev"] == "a" * 40
    # A hub that doesn't say what commit it read leaves it unrecorded
    del response["commit_sha"]
    _, lock = fetch({"project": "o/p", "path": "figures/a.png"}, "c.png")
    assert "git_rev" not in lock


def test_get_imports_with_updates(tmp_dir, monkeypatch):
    import base64

    from requests.exceptions import ConnectionError

    import calkit
    from calkit.provenance import (
        get_imports_with_updates,
        hash_path,
        write_import_lock,
    )

    served: dict = {}
    calls = []

    def get(path, params=None, **kwargs):
        calls.append(path)
        if served.get("offline"):
            raise ConnectionError("offline")
        name = path.rsplit("/", 1)[-1]
        if name == "private.png":
            raise ValueError("403")
        return {
            "content": base64.b64encode(served[name]).decode(),
            "commit_sha": served.get("commit_sha", "b" * 40),
        }

    monkeypatch.setattr(calkit.hub, "get", get)
    ck_info: dict = {"figures": [], "misc": []}
    for name in ["same.png", "newer.png", "private.png", "pinned.png"]:
        with open(name, "wb") as f:
            f.write(b"v1")
        ck_info["figures"].append(
            {"path": name, "imported_from": {"project": "o/p", "path": name}}
        )
        write_import_lock(name, {"hash": hash_path(name), "git_rev": "a" * 40})
    served.update({"same.png": b"v1", "newer.png": b"v2"})
    # One from a Git repo can't be checked without cloning it
    ck_info["misc"].append(
        {
            "path": "same.png",
            "imported_from": {"git_repo_url": "https://x/r.git", "path": "a"},
        }
    )
    # The source's commit moved, but only one file changed with it, and
    # one that can't be read is skipped
    ck_info["figures"] = ck_info["figures"][:3]
    assert get_imports_with_updates(ck_info) == ["newer.png"]
    assert len(calls) == 3
    # A recorded commit the source is still at needs no comparing
    served["commit_sha"] = "a" * 40
    assert get_imports_with_updates(ck_info) == []
    # Offline, checking stops at the first failure rather than waiting on
    # each import in turn
    served["offline"] = True
    calls.clear()
    assert get_imports_with_updates(ck_info) == []
    assert len(calls) == 1


def test_get_import_statuses(tmp_dir, monkeypatch):
    import base64
    import os
    import subprocess
    from types import SimpleNamespace

    import git as gitpy
    import requests

    import calkit
    from calkit.provenance import (
        get_import_statuses,
        hash_path,
        write_import_lock,
    )

    def get(path, params=None, **kwargs):
        name = path.rsplit("/", 1)[-1]
        return {
            "content": base64.b64encode(
                b"v2" if name == "newer.png" else b"v1"
            ).decode(),
            "commit_sha": "b" * 40,
        }

    served_etag = {"value": '"e1"'}

    def head(url, **kwargs):
        return SimpleNamespace(ok=True, headers={"ETag": served_etag["value"]})

    monkeypatch.setattr(calkit.hub, "get", get)
    monkeypatch.setattr(requests, "head", head)
    monkeypatch.setenv("CALKIT_HUB", "https://calkit.io")
    # A Git repo with an annotated tag, whose branch moves on later
    src = gitpy.Repo.init("src", initial_branch="main")
    with open("src/a.txt", "w") as f:
        f.write("a\n")
    src.git.add(A=True)
    src.git.commit(m="one", author="T <t@x.org>")
    first = src.head.commit.hexsha
    src.create_tag("v1", message="Version 1")

    def hub(path, git_ref=None, git_rev=first):
        source = {
            "kind": "calkit",
            "hub": "https://calkit.io",
            "project": "o/p",
        }
        source |= {"path": path} | ({"git_ref": git_ref} if git_ref else {})
        return {"source": source, "git_rev": git_rev}

    def git_lock(ref, rev=first):
        source = {
            "kind": "git",
            "repo_url": "src",
            "path": "a.txt",
            "ref": ref,
        }
        return {"source": source, "git_rev": rev}

    imports = {
        "same.png": (
            {"project": "o/p", "path": "same.png"},
            hub("same.png"),
        ),
        "newer.png": (
            {"project": "o/p", "path": "newer.png"},
            hub("newer.png"),
        ),
        "pinned.png": (
            {"project": "o/p", "path": "x", "git_ref": first[:9]},
            hub("x", git_ref=first[:9]),
        ),
        "moved.png": (
            {"project": "o/p", "path": "y"},
            hub("old/y", git_rev=None),
        ),
        "edited.png": (
            {"project": "o/p", "path": "edited.png"},
            {"git_rev": first},
        ),
        "gone.png": (
            {"project": "o/p", "path": "gone.png"},
            {"git_rev": first},
        ),
        "main.txt": (
            {"git_repo_url": "src", "path": "a.txt", "git_ref": "main"},
            git_lock("main"),
        ),
        "tag.txt": (
            {"git_repo_url": "src", "path": "a.txt", "git_ref": "v1"},
            git_lock("v1"),
        ),
        "unlocked.txt": (
            {"git_repo_url": "src", "path": "a.txt", "git_ref": "main"},
            git_lock("main", rev=None),
        ),
        "web.csv": (
            {"url": "https://x.org/web.csv"},
            {
                "source": {"kind": "url", "url": "https://x.org/web.csv"},
                "etag": '"e1"',
            },
        ),
        "bare.csv": (
            {"url": "https://x.org/bare.csv"},
            {"source": {"kind": "url", "url": "https://x.org/bare.csv"}},
        ),
    }
    ck_info: dict = {"figures": []}
    for path, (source, lock) in imports.items():
        with open(path, "wb") as f:
            f.write(b"v1")
        ck_info["figures"].append({"path": path, "imported_from": source})
        lock = {k: v for k, v in lock.items() if v is not None}
        write_import_lock(path, lock | {"hash": hash_path(path)})
    with open("edited.png", "ab") as f:
        f.write(b" changed")
    os.remove("gone.png")

    def statuses() -> dict:
        return {
            s["path"]: (s["status"], s["detail"])
            for s in get_import_statuses(ck_info)
        }

    got = statuses()
    assert got["same.png"] == ("up-to-date", None)
    assert got["newer.png"] == ("update-available", "at bbbbbbbbb")
    assert got["pinned.png"] == ("up-to-date", f"pinned to {first[:9]}")
    # calkit.yaml was edited to name another file, and not synced since
    assert got["moved.png"] == (
        "source-changed",
        "calkit.yaml names a different source",
    )
    assert got["edited.png"][0] == "edited"
    assert got["gone.png"][0] == "missing"
    assert got["main.txt"] == ("up-to-date", None)
    # An annotated tag is compared by the commit it points to
    assert got["tag.txt"] == ("up-to-date", None)
    # With no commit recorded, there's nothing to say it moved from
    assert got["unlocked.txt"] == (
        "unknown",
        "no commit was recorded when it was fetched",
    )
    # A URL is asked whether it still has the same version, not downloaded
    assert got["web.csv"] == ("up-to-date", None)
    assert got["bare.csv"] == ("unknown", "its server gave nothing to compare")
    served_etag["value"] = '"e2"'
    assert statuses()["web.csv"] == ("update-available", "its ETag changed")
    # A branch at a new commit may or may not have changed the file
    with open("src/b.txt", "w") as f:
        f.write("b\n")
    src.git.add(A=True)
    src.git.commit(m="two", author="T <t@x.org>")
    second = src.head.commit.hexsha
    got = statuses()
    assert got["main.txt"] == ("source-moved", f"main is at {second[:9]}")
    assert got["tag.txt"] == ("up-to-date", None)
    # A quick check leaves Git repos alone
    quick = get_import_statuses(ck_info, check_git=False)
    assert [s["status"] for s in quick if s["path"] == "main.txt"] == [
        "unknown"
    ]
    # A Git repo that doesn't answer stops the rest being asked, rather than
    # each waiting out its own timeout
    calls = []

    def timeout(*args, **kwargs):
        calls.append(args)
        raise subprocess.TimeoutExpired(args[0], 30)

    monkeypatch.setattr(subprocess, "run", timeout)
    got = statuses()
    assert len(calls) == 1
    assert (
        got["main.txt"][1]
        == got["tag.txt"][1]
        == ("the source couldn't be reached")
    )


def test_git_source_records_intent_not_resolved_state():
    # calkit.yaml says what to follow, which a person writes. Where
    # following it led -- the commit, the checksum -- goes in
    # .calkit/imports.json, so 'ref' is the only revision written here.
    # Pinning is writing a commit hash as the ref: a thing to follow that
    # happens never to move.
    from pydantic import ValidationError

    from calkit.models.core import MiscArtifact

    def source(**fields):
        return MiscArtifact(
            path="scripts/setup.sh", imported_from=fields
        ).model_dump(exclude_none=True)["imported_from"]

    sha = "0123456789abcdef0123456789abcdef01234567"
    intent = {"git_repo_url": "https://github.com/o/r.git", "path": "a.sh"}
    assert source(**intent, git_ref="main") == intent | {"git_ref": "main"}
    # Pinning, with no resolved commit anywhere in calkit.yaml
    assert source(**intent, git_ref=sha) == intent | {"git_ref": sha}
    # No ref at all means the repo's default branch
    assert source(**intent) == intent
    # 'git_rev' is still read for entries written before the split, and
    # still has to be a commit hash rather than something that moves
    assert source(**intent, git_rev=sha)["git_rev"] == sha
    with pytest.raises(ValidationError, match="goes in 'git_ref'"):
        source(**intent, git_rev="main")
    # Nesting under 'git' is refused: one way to write each source
    with pytest.raises(ValidationError, match="written flat"):
        MiscArtifact(path="s.sh", imported_from={"git": {"repo_url": "u"}})


def test_fetch_resolves_a_slashed_ref(tmp_dir):
    # A branch name can contain slashes, and a forge URL doesn't say where
    # the ref ends and the path begins. The split guessed when the URL is
    # read is checked against the repo and corrected, and the corrected one
    # is what gets recorded.
    import os

    import git as gitpy

    from calkit.provenance import fetch, source_from_location

    def commit(repo, message):
        repo.git.add("-A")
        repo.index.commit(
            message,
            author=gitpy.Actor("Tester", "t@example.com"),
            committer=gitpy.Actor("Tester", "t@example.com"),
        )

    src = os.path.abspath("src")
    os.makedirs(os.path.join(src, "scripts"))
    repo = gitpy.Repo.init(src, initial_branch="main")
    with open(os.path.join(src, "scripts", "a.sh"), "w") as f:
        f.write("on-main\n")
    commit(repo, "init")
    repo.git.checkout("-b", "feature/foo")
    with open(os.path.join(src, "scripts", "a.sh"), "w") as f:
        f.write("on-feature\n")
    commit(repo, "feat")
    repo.git.checkout("main")
    # As parsed, the ref is cut at one segment, which is wrong here
    source = source_from_location(
        "https://github.com/o/r/blob/feature/foo/scripts/a.sh"
    )
    assert source["git_ref"] == "feature"
    assert source["path"] == "foo/scripts/a.sh"
    source["git_repo_url"] = src
    out, lock = fetch(source, dest_path="a.sh")
    assert out["git_ref"] == "feature/foo"
    assert out["path"] == "scripts/a.sh"
    # What it resolved to comes back separately, for the lock file
    assert lock["git_rev"] and lock["hash"].startswith("sha256:")
    with open("a.sh") as f:
        assert f.read() == "on-feature\n"
    # A ref that resolves as recorded is never widened, even when a longer
    # one would also resolve
    single = source_from_location("https://github.com/o/r/blob/main/a.sh")
    single["git_repo_url"] = src
    single["path"] = "scripts/a.sh"
    out, _ = fetch(single, dest_path="b.sh")
    assert out["git_ref"] == "main"
    with open("b.sh") as f:
        assert f.read() == "on-main\n"


def test_importable_artifact_types_come_from_the_models():
    # Whether a kind can record an import is a fact about its model, so it
    # is read off them rather than listed by hand
    from typing import get_args

    from pydantic import BaseModel

    from calkit.models.core import ProjectInfo
    from calkit.provenance import (
        PROVENANCE_ARTIFACT_TYPES,
        get_importable_artifact_types,
    )

    importable = get_importable_artifact_types()
    assert set(importable) <= set(PROVENANCE_ARTIFACT_TYPES)
    # Every kind that is offered can actually record an import, and every
    # kind that can is offered, so the two can't drift apart. Tables and
    # presentations don't take 'imported_from' yet; adding it to one should
    # be all it takes to make it importable.
    for kind in PROVENANCE_ARTIFACT_TYPES:
        models = [
            arg
            for arg in get_args(ProjectInfo.model_fields[kind].annotation)
            for arg in (arg, *get_args(arg))
            if isinstance(arg, type) and issubclass(arg, BaseModel)
        ]
        assert models, kind
        takes_import = any("imported_from" in m.model_fields for m in models)
        assert (kind in importable) == takes_import, kind
    assert "datasets" in importable
    assert "tables" not in importable


def test_import_path_kind_help_lists_what_it_accepts():
    # The help text spells the kinds out, which is worth having and is a
    # second place they're written down. Held to the derived list so a kind
    # gaining 'imported_from' can't leave the help behind.
    from typing import get_args, get_type_hints

    from calkit.cli.import_ import import_path
    from calkit.provenance import get_importable_artifact_kinds

    hints = get_type_hints(import_path, include_extras=True)
    help_txt = next(
        meta.help for meta in get_args(hints["kind"]) if hasattr(meta, "help")
    )
    for kind in get_importable_artifact_kinds():
        assert f"'{kind}'" in help_txt, kind


def test_import_record_refuses_what_it_cannot_record():
    # These entries exist to be trusted, so a key the schema doesn't know
    # is refused rather than dropped. An untagged union that ignores extras
    # would let a misspelling, a key at the wrong level, or two sources at
    # once all validate while saying less than whoever wrote them meant.
    from pydantic import TypeAdapter, ValidationError

    from calkit.models.core import ImportedFromType

    ta = TypeAdapter(ImportedFromType)
    sha = "0123456789abcdef0123456789abcdef01234567"
    for bad in [
        # A Git source nested under 'git' rather than written flat
        {"git": {"repo_url": "u", "path": "a"}},
        # A misspelled field name
        {"url": "https://x/a.csv", "dat": "2026-01-01"},
        # Two sources at once: one of them would have been dropped
        {"url": "https://x/a.csv", "doi": "10.5281/zenodo.1"},
        {"project": "o/p", "path": "a.csv", "url": "https://x/a.csv"},
    ]:
        with pytest.raises(ValidationError):
            ta.validate_python(bad)
    # Each source on its own still validates, with its optional date
    for good in [
        {
            "git_repo_url": "u",
            "path": "a",
            "git_rev": sha,
            "date": "2026-01-01",
        },
        {"url": "https://x/a.csv", "date": "2026-01-01"},
        {"doi": "10.5281/zenodo.1"},
        {"project": "o/p", "path": "a.csv", "git_rev": "abc1234"},
    ]:
        assert ta.validate_python(good) is not None


def test_import_lock_store(tmp_dir):
    # The lock is keyed by path, sorted so diffs read as one import
    # changing, and tolerant of the list an older version wrote here
    import json
    import os

    from calkit.provenance import (
        IMPORT_LOCK_FPATH,
        hash_path,
        local_edit,
        read_import_locks,
        write_import_lock,
    )

    assert read_import_locks() == {}
    write_import_lock("b.txt", {"git_rev": "abc1234"})
    write_import_lock("a.txt", {"git_rev": "def5678"})
    assert list(read_import_locks()) == ["a.txt", "b.txt"]
    # Dropping one leaves the rest
    write_import_lock("b.txt", None)
    assert list(read_import_locks()) == ["a.txt"]
    # A commit recorded as 'rev', as earlier versions named it, reads as
    # 'git_rev', and is written that way from then on
    with open(IMPORT_LOCK_FPATH, "w") as f:
        json.dump({"a.txt": {"rev": "def5678"}, "e.txt": {"git_rev": "1"}}, f)
    assert read_import_locks()["a.txt"] == {"git_rev": "def5678"}
    write_import_lock("e.txt", {"git_rev": "2"})
    with open(IMPORT_LOCK_FPATH) as f:
        assert json.load(f) == {
            "a.txt": {"git_rev": "def5678"},
            "e.txt": {"git_rev": "2"},
        }
    # An older version appended a list of Zenodo events here; it is read as
    # absent rather than crashing, since nothing ever consumed it
    with open(IMPORT_LOCK_FPATH, "w") as f:
        json.dump([{"from": "zenodo"}], f)
    assert read_import_locks() == {}
    # A checksum tells an edited file from an untouched one, and says
    # nothing when there is nothing to compare against
    with open("f.txt", "w") as f:
        f.write("one\n")
    lock = {"hash": hash_path("f.txt")}
    assert not local_edit("f.txt", lock)
    with open("f.txt", "a") as f:
        f.write("edited\n")
    assert local_edit("f.txt", lock)
    assert not local_edit("f.txt", None)
    assert not local_edit("f.txt", {"git_rev": "abc1234"})
    # A hash written by a version using a different algorithm is not
    # mistaken for an edited file; it just can't be compared
    assert not local_edit("f.txt", {"hash": "blake3:" + "0" * 64})
    assert not local_edit("missing.txt", lock)
    # A directory is hashed over its entries and their contents, so a
    # refresh can tell that one was edited before replacing it wholesale
    os.makedirs(os.path.join("d", "sub"), exist_ok=True)
    with open(os.path.join("d", "sub", "x.txt"), "w") as f:
        f.write("one\n")
    before = hash_path("d")
    assert before is not None
    with open(os.path.join("d", "sub", "x.txt"), "a") as f:
        f.write("edited\n")
    assert hash_path("d") != before
    dir_lock = {"hash": before}
    assert local_edit("d", dir_lock)
    # A renamed file is a change too, even with identical content
    os.rename(os.path.join("d", "sub", "x.txt"), os.path.join("d", "sub", "y"))
    assert hash_path("d") != before
    assert hash_path("nowhere-at-all") is None
    # 'fetched' says when this version arrived, not when it was last
    # checked for, so re-recording the same state leaves the file alone --
    # otherwise every refresh would be a commit
    write_import_lock("c.txt", {"git_rev": "abc1234", "fetched": "2026-01-01"})
    write_import_lock("c.txt", {"git_rev": "abc1234", "fetched": "2026-06-30"})
    assert read_import_locks()["c.txt"]["fetched"] == "2026-01-01"
    # A different revision is a new version, so the time moves
    write_import_lock("c.txt", {"git_rev": "def5678", "fetched": "2026-06-30"})
    assert read_import_locks()["c.txt"]["fetched"] == "2026-06-30"


def test_import_paths_must_stay_in_the_project(tmp_dir):
    # An import writes to its path and then hands it to 'git add', so one
    # pointing out of the project would clobber a file elsewhere and then
    # fail confusingly. Checked before anything is fetched or written.
    import os
    import subprocess

    import calkit
    from calkit.provenance import check_project_path

    assert check_project_path("scripts/setup.sh") == ""
    assert check_project_path("a/../b.txt") == ""
    for bad in ["../escape.txt", "/etc/hosts", "a/../../escape.txt"]:
        assert check_project_path(bad), bad
    subprocess.run(["calkit", "init"], check=True, capture_output=True)
    ck_info = calkit.load_calkit_info()
    ck_info["misc"] = [
        {"path": "../escape.txt", "imported_from": {"url": "https://x/a"}}
    ]
    calkit.save_calkit_info(ck_info)
    res = subprocess.run(
        ["calkit", "sync", "import", "../escape.txt"],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "points outside the project" in res.stdout + res.stderr
    assert not os.path.exists(os.path.join("..", "escape.txt"))


def test_update_all_with_nothing_refreshable(tmp_dir):
    # Every target skipped means nothing to record or commit, and a
    # project whose only import is a DOI has no lock file to stage --
    # staging one anyway used to raise a git pathspec error before these
    # diagnostics could print
    import os
    import subprocess

    import calkit

    subprocess.run(["calkit", "init"], check=True, capture_output=True)
    ck_info = calkit.load_calkit_info()
    ck_info["misc"] = [
        {"path": "r.txt", "imported_from": {"doi": "10.5281/zenodo.1"}}
    ]
    calkit.save_calkit_info(ck_info)
    res = subprocess.run(
        ["calkit", "sync", "import", "--all"],
        capture_output=True,
        text=True,
    )
    combined = res.stdout + res.stderr
    assert res.returncode != 0
    assert "Skipped r.txt" in combined
    assert "Nothing refreshed; 1 skipped" in combined
    assert "pathspec" not in combined
    # A lock file that isn't JSON is reported rather than read as empty,
    # which would discard every other import's state on the next write
    os.makedirs(".calkit", exist_ok=True)
    with open(os.path.join(".calkit", "imports.json"), "w") as f:
        f.write("{ not json")
    res = subprocess.run(
        ["calkit", "sync", "import", "--all"],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "not valid JSON" in res.stdout + res.stderr


def test_import_record_accepts_the_shapes_people_write():
    # Checked against the imported_from entries in real projects, which
    # is where these shorthands came from: a bare string, a Git source
    # written flat, and an origin that can only be described.
    from pydantic import TypeAdapter, ValidationError

    from calkit.models.core import ImportedFromType

    ta = TypeAdapter(ImportedFromType)

    def dump(v):
        return ta.validate_python(v).model_dump(exclude_none=True)

    # A bare string is the obvious thing to write, and telling a DOI from
    # a URL is the same job 'calkit import path' already does
    assert dump("https://doi.org/10.5281/zenodo.3960218") == {
        "doi": "10.5281/zenodo.3960218"
    }
    assert dump("https://example.com/a.csv") == {
        "url": "https://example.com/a.csv"
    }
    # A Git source written flat, the way a project source is. 'path' is
    # unambiguous because it sits inside imported_from and the key beside
    # it says which source it belongs to.
    assert dump(
        {"git_repo_url": "https://github.com/o/r", "path": "a.sh"}
    ) == {
        "git_repo_url": "https://github.com/o/r",
        "path": "a.sh",
    }
    # Nesting under 'git' is refused rather than quietly accepted as a
    # second spelling
    with pytest.raises(ValidationError, match="written flat"):
        ta.validate_python(
            {"git": {"repo_url": "https://github.com/o/r", "path": "a.sh"}}
        )
    # An origin that can be stated but not resolved
    assert dump({"description": "Emailed by someone@example.com."}) == {
        "description": "Emailed by someone@example.com."
    }
    # Every variant can carry a date and a description, so the four agree
    # on what they are able to say
    for source in [
        {"url": "https://x/a"},
        {"doi": "10.5281/zenodo.1"},
        {"project": "o/p", "path": "a.csv"},
        {"git_repo_url": "u", "path": "a"},
    ]:
        out = dump(source | {"date": "2026-01-01", "description": "why"})
        assert out["description"] == "why"
        assert str(out["date"]) == "2026-01-01"
    # Accepting shorthands doesn't mean accepting typos
    for bad in [
        {"descriptionn": "typo"},
        {"url": "https://x/a", "dat": "2026-01-01"},
    ]:
        with pytest.raises(ValidationError):
            ta.validate_python(bad)


def test_import_search_is_wider_than_provenance_scoring():
    # Two different questions, so two different lists. Which kinds are
    # held to having provenance is a judgement about what a project owes
    # a reader; which kinds can carry an import is a fact about the
    # models. A notebook is usually written by the project's own authors,
    # so it isn't scored --- but an entry that does say where it came from
    # is honored rather than dropped.
    from calkit.models.core import Notebook
    from calkit.provenance import (
        PROVENANCE_ARTIFACT_TYPES,
        get_artifact_types_with_imports,
        get_importable_artifact_kinds,
    )

    searched = get_artifact_types_with_imports()
    assert "notebooks" in searched
    assert "notebooks" not in PROVENANCE_ARTIFACT_TYPES
    # ...and no 'calkit import path --kind notebook', since taking someone
    # else's notebook as a starting point is a different thing from
    # importing a file, and isn't designed yet
    assert "notebook" not in get_importable_artifact_kinds()
    # The field is real, not silently dropped
    nb = Notebook.model_validate(
        {"path": "nb.ipynb", "imported_from": {"git_repo_url": "u"}}
    )
    assert nb.imported_from is not None
    # Every scored kind that can record an import is searched too, so
    # nothing is scored for provenance it has no way to express
    for kind in PROVENANCE_ARTIFACT_TYPES:
        if kind in searched:
            continue
        assert kind in ("tables", "presentations"), kind


def test_has_provenance():
    from calkit.provenance import has_provenance, how_to_define_origin

    person = {"email": "a@b.c"}
    assert has_provenance({"path": "data/measured.csv", "created_by": person})
    assert has_provenance({"path": "figures/photo.JPEG", "created_by": person})
    assert not has_provenance(
        {"path": "figures/plot.PNG", "created_by": person}
    )
    assert not has_provenance({"path": "figures/plot.pdf"})
    assert has_provenance({"path": "figures/plot.png", "stage": "plot"})
    # Or the stage is found from the pipeline's outputs
    ck_info = {
        "pipeline": {"stages": {"plot": {"outputs": ["figures/a.pdf"]}}}
    }
    assert has_provenance({"path": "figures/a.pdf"}, ck_info)
    assert not has_provenance({"path": "figures/b.pdf"}, ck_info)
    assert has_provenance(
        {"path": "figures/plot.png", "imported_from": {"doi": "10.1/x"}}
    )
    assert "created_by" in how_to_define_origin("data/measured.csv")
    assert "created_by" not in how_to_define_origin("figures/plot.png")


def test_find_provenance_gaps():
    import posixpath

    from calkit.provenance import find_provenance_gaps

    ck_info = {
        "datasets": [
            # Listed before the folder that records its origin
            {"path": "data/imported/listed.csv"},
            {"path": "data/imported", "imported_from": {"doi": "10.1/x"}},
            {"path": "data/measured.csv", "created_by": {"email": "a@b.c"}},
            # Only described, so nobody else can check it
            {"path": "data/box.csv", "imported_from": "Our Box folder"},
            {
                "path": "data/laptop.csv",
                "imported_from": {"description": "My laptop"},
            },
            {"path": "data/web.csv", "imported_from": "https://x.org/w.csv"},
        ],
        "misc": [
            {"path": "photos", "created_by": {"email": "a@b.c"}},
            # A bare folder listed before a file in it with an origin
            {"path": "drawings"},
            {"path": "drawings/sketch.jpeg", "created_by": {"email": "a@b.c"}},
        ],
        # Taken at its word, though the stage isn't compiled yet
        "figures": [{"path": "figures/new.png", "stage": "not-compiled"}],
    }
    dvc_yaml = {
        "stages": {
            "clean": {
                "cmd": "python clean.py",
                "deps": ["clean.py", "../data/raw.csv"],
                "outs": ["../data/clean"],
                "wdir": "scripts",
            },
            "fit": {
                "cmd": "python fit.py",
                "deps": [
                    "fit.py",
                    "data/clean",
                    "data/imported/a.csv",
                    "data/measured.csv",
                    ".calkit/env-locks/py.json",
                ],
                "outs": [{"figures/fit.png": {"cache": False}}],
            },
            # Never run, so its expansions aren't known
            "sweep": {
                "matrix": {"n": [1, 2]},
                "cmd": "python sweep.py ${item.n}",
                "deps": ["mystery.csv"],
                "outs": ["figures/sweep-${item.n}.png"],
            },
            "summarize": {
                "cmd": "python summarize.py",
                "deps": ["summarize.py", "params.yaml", "data/loose.json"],
                "outs": ["results/summary.json"],
            },
            # Plots made one by one into a folder, which another copies
            "plot": {
                "cmd": "python plot.py",
                "deps": ["plot.py", "data/measured.csv"],
                "outs": ["plots/a.png"],
            },
            "plot-raw": {
                "cmd": "python plot-raw.py",
                "deps": ["plot-raw.py", "data/raw.csv"],
                "outs": ["plots/b.png"],
            },
            "copy-plots": {
                "cmd": "calkit map-paths",
                "deps": ["plots"],
                "outs": ["paper/plots"],
            },
            # Named like the folder above, but nothing writes into it
            "copy-plot": {
                "cmd": "calkit map-paths",
                "deps": ["plot"],
                "outs": ["paper/plot"],
            },
            # Writes into the folder it reads
            "tidy": {
                "cmd": "python tidy.py",
                "deps": ["tidy.py", "inbox"],
                "outs": ["inbox/tidy.csv"],
            },
        }
    }
    # A run records its inputs, which is what's followed where it exists
    dvc_lock = {
        "stages": {
            "summarize": {
                "deps": [
                    {"path": "summarize.py"},
                    {"path": "params.yaml"},
                    {"path": "data/loose.json"},
                ],
                "outs": [{"path": "results/summary.json"}],
            }
        }
    }
    data = {".csv", ".json", ".png"}
    # What's on disk in the folders stages write into, besides their outputs
    listing = {
        "plots": ["a.png", "b.png", "photo.png", "scan.png.dvc", ".gitignore"],
        "plot": ["old.png"],
        "inbox": ["tidy.csv", "dropped.csv"],
    }

    def gaps(paths: list[str]) -> list[str]:
        return [
            str(gap)
            for gap in find_provenance_gaps(
                paths,
                ck_info=ck_info,
                dvc_yaml=dvc_yaml,
                dvc_lock=dvc_lock,
                is_data=lambda p: (
                    p.startswith("data/")
                    or posixpath.splitext(p)[1] in data
                    or p in listing
                ),
                listdir=lambda p: listing.get(p, []),
            )
        ]

    # Followed back through two stages to raw data nothing accounts for,
    # while an import, a measurement, code, and Calkit's bookkeeping are
    # all fine
    assert gaps(["figures/fit.png"]) == [
        "origin not defined for data/raw.csv (figures/fit.png "
        "<- stage fit <- data/clean <- stage clean <- data/raw.csv)"
    ]
    # Something shown that nothing produces is a gap itself, unless it's
    # written by hand, e.g., a table typed in LaTeX
    assert gaps(["figures/drawn.png", "tables/typed.tex"]) == [
        "origin not defined for figures/drawn.png"
    ]
    # Config is fine, and loose data is reported once however many paths
    # lead to it
    assert gaps(["results/summary.json", "results/summary.json"]) == [
        "origin not defined for data/loose.json "
        "(results/summary.json <- stage summarize <- data/loose.json)"
    ]
    assert gaps(["figures/new.png"]) == []
    # Any entry covering a path can record its origin, in any order
    assert gaps(["data/imported/listed.csv", "drawings/sketch.jpeg"]) == []
    # A person can take a photo, but a PNG is exported from something
    assert gaps(["photos/site.jpeg", "photos/export.png"]) == [
        "origin not defined for photos/export.png"
    ]
    # An import is fine when it names a source someone else can check
    assert gaps(["data/web.csv"]) == []
    assert gaps(["data/box.csv", "data/laptop.csv"]) == [
        "data/box.csv is imported from somewhere that can't be checked",
        "data/laptop.csv is imported from somewhere that can't be checked",
    ]
    # A folder is followed back through the stages making what's in it,
    # and what else is in it is a gap of its own, pulled or not
    assert gaps(["paper/plots/a.png"]) == [
        "origin not defined for data/raw.csv (paper/plots/a.png "
        "<- stage copy-plots <- plots <- plots/b.png <- stage plot-raw "
        "<- data/raw.csv)",
        "origin not defined for plots/photo.png (paper/plots/a.png "
        "<- stage copy-plots <- plots <- plots/photo.png)",
        "origin not defined for plots/scan.png (paper/plots/a.png "
        "<- stage copy-plots <- plots <- plots/scan.png)",
    ]
    # A folder nothing writes into is a gap as a whole
    assert gaps(["paper/plot"]) == [
        "origin not defined for plot (paper/plot <- stage copy-plot <- plot)"
    ]
    # A stage's own output doesn't account for the folder it reads
    assert gaps(["inbox/tidy.csv"]) == [
        "origin not defined for inbox/dropped.csv (inbox/tidy.csv "
        "<- stage tidy <- inbox <- inbox/dropped.csv)"
    ]
    # A matrix stage that hasn't run produces nothing known yet
    assert gaps(["figures/sweep-1.png"]) == [
        "origin not defined for figures/sweep-1.png"
    ]


def test_is_data_path(tmp_path):
    from calkit.provenance import is_data_path

    def is_data(path: str) -> bool:
        return is_data_path(
            path,
            is_file=lambda p: (tmp_path / p).is_file(),
            is_dir=lambda p: (tmp_path / p).is_dir(),
            listdir=lambda p: [c.name for c in (tmp_path / p).iterdir()],
        )

    (tmp_path / "data" / "raw" / "deep").mkdir(parents=True)
    (tmp_path / "data" / "raw" / "deep" / "x.csv").write_text("a\n")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "plot.py").write_text("")
    (tmp_path / "big").mkdir()
    (tmp_path / "big.dvc").write_text("outs: []\n")
    (tmp_path / "pointers").mkdir()
    (tmp_path / "pointers" / "raw.csv.dvc").write_text("outs: []\n")
    (tmp_path / "store.zarr" / "0").mkdir(parents=True)
    (tmp_path / "store.zarr" / "0" / "0").write_text("")
    (tmp_path / "nested" / "store.zarr").mkdir(parents=True)
    # A data file, or a folder with one anywhere inside, is data
    assert is_data("data/raw/deep/x.csv")
    assert is_data("data")
    assert is_data("figures/drawn.PNG")
    # Code and config aren't, nor is a folder of code
    assert not is_data("scripts/plot.py")
    assert not is_data("scripts")
    assert not is_data("params.yaml")
    # Anything DVC tracks is, including inside a tracked folder, whatever
    # its kind
    assert is_data("big")
    assert is_data("big/notes.txt")
    # A folder of DVC pointers is data before anything is pulled, and a
    # store is data by its name, whatever its insides are called
    assert is_data("pointers")
    assert is_data("store.zarr")
    assert is_data("nested")


def test_get_import_info():
    from calkit.provenance import get_import_info

    # A bare string is read the way the calkit.yaml schema reads it
    assert get_import_info(None) is None
    assert get_import_info({"doi": "10.1/x"}) == {"doi": "10.1/x"}
    assert get_import_info("https://doi.org/10.5281/zenodo.3960218") == {
        "doi": "10.5281/zenodo.3960218"
    }
    assert get_import_info("https://example.com/data.csv") == {
        "url": "https://example.com/data.csv"
    }
    assert get_import_info("a colleague's USB stick") == {
        "description": "a colleague's USB stick"
    }
    # Links that aren't http(s) are dropped, since they're shown as links,
    # but SSH clone URLs are kept
    assert get_import_info(
        {"url": "javascript:alert(1)", "date": "2026-01-02"}
    ) == {"date": "2026-01-02"}
    assert get_import_info(
        {"git_repo_url": " JavaScript://github.com/%0Aalert(1)", "path": "a"}
    ) == {"path": "a"}
    assert get_import_info({"git_repo_url": "git@github.com:a/b"}) == {
        "git_repo_url": "git@github.com:a/b"
    }
    # A bare domain is a website, as people write one, but a word isn't
    assert get_import_info({"url": "example.com/data.csv"}) == {
        "url": "https://example.com/data.csv"
    }
    assert get_import_info({"url": "data"}) == {}
    # Nor is a file name
    for path in ["data.csv", "results/fit.json", "Figure.PNG", "a.b.tar"]:
        assert get_import_info({"url": path}) == {}, path
    assert get_import_info({"url": "data.example.org"}) == {
        "url": "https://data.example.org"
    }


def test_get_path_provenance():
    import json

    from calkit.provenance import get_path_provenance

    files = {
        "results/metrics.json": json.dumps({"rmse": 0.12, "fit": {"b": 1.2}}),
        "scripts/analyze.py": "",
        "scripts/plot.py": "",
        "results/plot.json": "{}",
        "data/raw.csv": "",
        "data/downloaded/a.csv": "",
        "paper/drawn.svg": "",
        "paper/figures/plot.png": "",
        "figures/plot.png": "",
        "nbs/fit.ipynb": "{}",
        ".calkit/notebooks/outputs/nbs/fit.ipynb/values.json": json.dumps(
            {"k": 0.25}
        ),
    }
    ck_info = {
        "environments": {"py": {"kind": "uv", "path": "pyproject.toml"}},
        "datasets": [
            {"path": "data/downloaded", "imported_from": "https://x.org/d"},
        ],
        "figures": [
            {
                "path": "paper/drawn.svg",
                "created_by": {"name": "Ada", "with_ai": "Claude"},
            },
        ],
        "pipeline": {
            "stages": {
                "analyze": {
                    "kind": "python-script",
                    "script_path": "scripts/analyze.py",
                    "environment": "py",
                    "outputs": ["results/metrics.json", "figures/plot.png"],
                },
                "fit": {
                    "kind": "jupyter-notebook",
                    "notebook_path": "nbs/fit.ipynb",
                    "environment": "py",
                    "cell_outputs": [
                        {"kind": "value", "cell_id": "a", "variable_name": "k"}
                    ],
                },
                "plot": {
                    "kind": "python-script",
                    "script_path": "scripts/plot.py",
                    "outputs": ["results/plot.json"],
                },
                "copy-figs": {
                    "kind": "map-paths",
                    "paths": [
                        {
                            "kind": "file-to-file",
                            "src": "figures/plot.png",
                            "dest": "paper/figures/plot.png",
                        }
                    ],
                },
                "notes": {
                    "kind": "markdown",
                    "target_path": "docs/notes.md",
                    "pdf": {"environment": "tex"},
                },
            }
        },
    }
    dvc_yaml = {
        "stages": {
            "analyze": {
                "cmd": "python scripts/analyze.py",
                "deps": [
                    "scripts/analyze.py",
                    "pyproject.toml",
                    "data/raw.csv",
                    "data/downloaded",
                ],
                "outs": ["results/metrics.json", "figures/plot.png"],
            },
            "plot": {
                "cmd": "uv run --locked --script scripts/plot.py",
                "deps": [
                    "scripts/plot.py",
                    "scripts/plot.py.lock",
                    ".python-version",
                    "data/raw.csv",
                ],
                "outs": ["results/plot.json"],
            },
            "copy-figs": {
                "cmd": "calkit map-paths",
                "deps": ["figures/plot.png"],
                "outs": ["paper/figures/plot.png"],
            },
            # What the Markdown stage generates for its PDF
            "notes/pdf": {
                "cmd": "calkit latex from-markdown docs/notes.md",
                "deps": ["docs/notes.md"],
                "outs": ["docs/notes.pdf"],
            },
            "fit": {
                "cmd": "calkit nb execute nbs/fit.ipynb",
                "deps": [".calkit/notebooks/cleaned/nbs/fit.ipynb"],
                "outs": [
                    ".calkit/notebooks/outputs/nbs/fit.ipynb/values.json"
                ],
            },
            # What compiling makes for an iterated stage detecting its
            # inputs
            "each/detect-inputs": {
                "cmd": "calkit detect stage-inputs each",
                "deps": ["scripts/each.py", "data/downloaded"],
                "outs": [".calkit/detected-inputs/each/a.json"],
            },
            "each[a]": {
                "cmd": "python scripts/each.py a",
                "deps": [
                    ".calkit/detected-inputs/each/a.json",
                    "scripts/each.py",
                ],
                "outs": ["figures/each/a.png"],
            },
        }
    }
    dvc_lock = {
        "stages": {
            name: {
                "deps": [{"path": d} for d in stage["deps"]],
                "outs": [{"path": o} for o in stage["outs"]],
            }
            for name, stage in dvc_yaml["stages"].items()
        }
    }

    def get(path, key=None, statuses=None):
        return get_path_provenance(
            path,
            key=key,
            ck_info=ck_info,
            dvc_yaml=dvc_yaml,
            dvc_lock=dvc_lock,
            stage_statuses=statuses
            or {
                "analyze": {"status": "up-to-date"},
                "copy-figs": {"status": "up-to-date"},
                "fit": {"status": "up-to-date"},
                "each@a": {"status": "stale"},
            },
            is_file=lambda p: p in files,
            is_dir=lambda p: p == "data/downloaded",
            listdir=lambda p: ["a.csv"] if p == "data/downloaded" else [],
            read_bytes=lambda p: files[p].encode(),
        )

    # A value in a results file, the stage making it, what to open to change
    # it, and what it reads, but not its environment's spec, nor raw data
    # with no origin that the gaps say
    metrics = get("results/metrics.json", key="fit.b")
    assert metrics["exists"] and metrics["value"] == 1.2
    assert metrics["stage"] == "analyze"
    assert metrics["stage_kind"] == "python-script"
    assert metrics["source"] == "scripts/analyze.py"
    assert metrics["inputs"] == ["data/raw.csv", "data/downloaded"]
    assert metrics["stage_status"] == {"status": "up-to-date"}
    assert [g["path"] for g in metrics["gaps"]] == ["data/raw.csv"]
    # One an item's own stage makes is made by the item
    each = get("figures/each/a.png")
    assert each["stage"] == "each@a"
    assert each["stage_status"] == {"status": "stale"}
    assert each["inputs"] == ["scripts/each.py"]
    # Nor the environment a script declares
    assert get("results/plot.json")["inputs"] == ["data/raw.csv"]
    assert get("results/metrics.json", key="nope")["value_error"] == (
        "nope isn't in results/metrics.json"
    )
    # A value cited from a notebook is the one its cells saved
    fit = get("nbs/fit.ipynb", key="k")
    assert fit["value"] == 0.25
    assert fit["stage"] == "fit"
    # A copy is described by what made the original, and is stale if the
    # copy is
    copy = get(
        "paper/figures/plot.png",
        statuses={
            "analyze": {"status": "up-to-date"},
            "copy-figs": {"status": "stale"},
        },
    )
    assert copy["copied_from"] == "figures/plot.png"
    assert copy["copy_stage"] == "copy-figs" and copy["stage"] == "analyze"
    assert copy["stale_reason"] == "pipeline"
    # So is one whose stage has never run, so hasn't made it yet
    not_run = get(
        "results/metrics.json",
        statuses={
            "analyze": {"status": "not-run"},
            "copy-figs": {"status": "up-to-date"},
        },
    )
    assert not_run["stale_reason"] == "pipeline"
    # What calkit.yaml says it came from, including for a folder it's in
    drawn = get("paper/drawn.svg")
    assert drawn["origin"] == "Created by Ada with Claude"
    assert drawn["stage"] is None and drawn["gaps"] == []
    imported = get("data/downloaded/a.csv")
    assert imported["origin_url"] == "https://x.org/d"
    assert imported["origin_path"] == "data/downloaded"
    # What detecting a stage's inputs reads, the stage does
    assert imported["input_to_stages"] == ["analyze", "each"]
    # What the stages reading it make, e.g., a figure from this data, but
    # not the inputs they're detected to read
    assert imported["used_in"] == [
        {"path": "results/metrics.json", "stage": "analyze"},
        {"path": "figures/plot.png", "stage": "analyze"},
        {"path": "figures/each/a.png", "stage": "each"},
    ]
    assert get("results/plot.json")["used_in"] == []
    # A generated stage's output is described by the stage it's from
    notes = get("docs/notes.pdf")
    assert notes["stage"] == "notes/pdf"
    assert notes["stage_kind"] == "markdown"
    assert notes["source"] == "docs/notes.md"
    # Something nothing makes or records is a gap itself
    assert [g["path"] for g in get("data/raw.csv")["gaps"]] == ["data/raw.csv"]
    assert not get("missing.png")["exists"]


def test_get_provenance_chain():
    import json

    from calkit.dvc import stage_lock_hash
    from calkit.provenance import get_provenance_chain

    files = {
        "scripts/clean.py": "",
        "scripts/analyze.py": "",
        "data/raw.csv": "",
        "data/downloaded/a.csv": "",
        "data/clean.csv": "",
        "results/metrics.json": json.dumps({"fit": {"b": 1.2}}),
        "results/fit.json": "{}",
        "figures/plot.png": "",
        "paper/figures/plot.png": "",
        "nbs/fit.ipynb": "{}",
        ".calkit/notebooks/outputs/nbs/fit.ipynb/values.json": json.dumps(
            {"k": 0.25}
        ),
    }
    ck_info = {
        "environments": {
            "py": {"kind": "uv", "path": "pyproject.toml"},
            "tex": {"kind": "docker", "image": "texlive"},
        },
        "datasets": [
            {"path": "data/downloaded", "imported_from": "https://x.org/d"},
        ],
        "pipeline": {
            "stages": {
                "clean": {
                    "kind": "python-script",
                    "script_path": "scripts/clean.py",
                    "environment": "py",
                },
                "analyze": {
                    "kind": "python-script",
                    "script_path": "scripts/analyze.py",
                    "environment": "py:tex",
                },
                "copy-figs": {
                    "kind": "map-paths",
                    "environment": "_system",
                    "paths": [
                        {
                            "kind": "file-to-file",
                            "src": "figures/plot.png",
                            "dest": "paper/figures/plot.png",
                        }
                    ],
                },
                "fit": {
                    "kind": "jupyter-notebook",
                    "notebook_path": "nbs/fit.ipynb",
                    "environment": "py",
                },
            }
        },
    }
    dvc_yaml = {
        "stages": {
            "clean": {
                "cmd": "python scripts/clean.py",
                "deps": ["scripts/clean.py", "uv.lock", "data/raw.csv"],
                "outs": ["data/clean.csv"],
            },
            "analyze": {
                "cmd": "python scripts/analyze.py",
                "deps": [
                    "scripts/analyze.py",
                    "data/clean.csv",
                    "data/downloaded",
                ],
                "outs": ["results/metrics.json", "figures/plot.png"],
            },
            "copy-figs": {
                "cmd": "calkit map-paths",
                "deps": ["figures/plot.png"],
                "outs": ["paper/figures/plot.png"],
            },
            "fit": {
                "cmd": "calkit nb execute nbs/fit.ipynb",
                "deps": ["data/clean.csv"],
                "outs": [
                    ".calkit/notebooks/outputs/nbs/fit.ipynb/values.json",
                    "results/fit.json",
                ],
            },
        }
    }
    dvc_lock = {
        "stages": {
            name: {
                "cmd": stage["cmd"],
                "deps": [{"path": d, "md5": "1"} for d in stage["deps"]],
                "outs": [{"path": o, "md5": "2"} for o in stage["outs"]],
            }
            for name, stage in dvc_yaml["stages"].items()
        }
    }
    up_to_date = {"status": "up-to-date", "modified_inputs": []}
    run = {
        "start_time": "2026-11-20T16:33:05",
        "git_rev": "a8248fa0eb",
        "dvc_lock_hash": stage_lock_hash(dvc_lock["stages"]["clean"]),
        "agent": {"name": "Claude Code"},
    }

    def get(
        path: str,
        key: str | None = None,
        statuses: dict | None = None,
        frozen: set[str] | None = None,
        frozen_changes: dict | None = None,
        yaml: dict | None = None,
        gone: tuple[str, ...] = (),
    ) -> dict:
        return get_provenance_chain(
            path,
            key=key,
            ck_info=ck_info,
            dvc_yaml=yaml or dvc_yaml,
            dvc_lock=dvc_lock,
            stage_statuses=(
                {name: up_to_date for name in dvc_yaml["stages"]}
                if statuses is None
                else statuses
            ),
            frozen=frozen,
            frozen_changes=frozen_changes,
            # A record for outputs dvc.lock no longer has is no last run
            stage_runs={"clean": run, "analyze": run},
            is_file=lambda p: p in files and p not in gone,
            is_dir=lambda p: p == "data/downloaded",
            listdir=lambda p: ["a.csv"] if p == "data/downloaded" else [],
            read_bytes=lambda p: files[p].encode(),
        )

    # The path's own provenance, then each stage behind it, nearest first,
    # with its environments, last run, and what each input came from
    chain = get("results/metrics.json", key="fit.b")
    assert chain["value"] == 1.2 and chain["stage"] == "analyze"
    assert chain["up_to_date"] is True and chain["on_disk"]
    assert [(s["name"], s["depth"]) for s in chain["stages"]] == [
        ("analyze", 0),
        ("clean", 1),
    ]
    analyze, clean = chain["stages"]
    assert analyze["source"] == "scripts/analyze.py"
    assert analyze["lock_command"] == "python scripts/analyze.py"
    assert [e["name"] for e in analyze["environments"]] == ["py", "tex"]
    assert analyze["environments"][0]["lock_path"] == "uv.lock"
    assert analyze["environments"][1]["lock_path"] == (".calkit/env-locks/tex")
    assert analyze["last_run"] is None and clean["last_run"] == run
    assert analyze["makes"] == ["results/metrics.json"]
    assert clean["makes"] == ["data/clean.csv"]
    inputs = {i["path"]: i for i in analyze["inputs"]}
    assert list(inputs) == ["data/clean.csv", "data/downloaded"]
    assert inputs["data/clean.csv"]["stage"] == "clean"
    assert inputs["data/downloaded"]["origin_url"] == "https://x.org/d"
    assert inputs["data/downloaded"]["gaps"] == []
    # Raw data nothing records the origin of is said where it's read
    assert clean["inputs"] == [
        {
            "path": "data/raw.csv",
            "exists": True,
            "on_disk": True,
            "new": False,
            "removed": False,
            "modified": False,
            "stage": None,
            "copied_from": None,
            "copy_stage": None,
            "origin": None,
            "origin_url": None,
            "gaps": [{"path": "data/raw.csv", "unchecked": False}],
        }
    ]
    assert [g["path"] for g in chain["gaps"]] == ["data/raw.csv"]
    # A stage out of date upstream leaves everything after it waiting, and
    # says which of its inputs changed
    stale = {"status": "stale", "modified_inputs": ["data/raw.csv"]}
    chain = get(
        "paper/figures/plot.png",
        statuses={n: up_to_date for n in dvc_yaml["stages"]}
        | {"clean": stale},
    )
    assert chain["up_to_date"] is False
    assert chain["copied_from"] == "figures/plot.png"
    analyze, clean = chain["stages"]
    assert analyze["makes"] == ["figures/plot.png"]
    assert analyze["waiting_on"] == ["data/clean.csv"]
    assert clean["waiting_on"] == []
    assert clean["inputs"][0]["modified"]
    # A frozen one with outdated inputs isn't waited on, since running the
    # pipeline won't remake it, and says what changed if that's known
    ck_info["pipeline"]["stages"]["clean"]["frozen"] = True
    chain = get(
        "results/metrics.json",
        frozen={"clean", "analyze"},
        frozen_changes={"clean": ["data/raw.csv"]},
    )
    analyze, clean = chain["stages"]
    assert chain["up_to_date"] is False
    assert analyze["waiting_on"] == [] and analyze["after_frozen"] == ["clean"]
    assert not analyze["frozen"] and analyze["frozen_changes"] is None
    assert clean["frozen"] and clean["frozen_changes"] == ["data/raw.csv"]
    chain = get("results/metrics.json", frozen={"clean", "analyze"})
    assert chain["stages"][1]["frozen_changes"] == []
    # One that's current is as current as if it weren't frozen
    chain = get("results/metrics.json", frozen_changes={})
    assert chain["up_to_date"] is True
    assert chain["stages"][1]["frozen_changes"] is None
    del ck_info["pipeline"]["stages"]["clean"]["frozen"]
    # What a stage reads now that it didn't when it last ran is listed, and
    # followed, and what it no longer reads is said
    yaml = {
        "stages": dvc_yaml["stages"]
        | {
            "analyze": dvc_yaml["stages"]["analyze"]
            | {
                "deps": [
                    "scripts/analyze.py",
                    "data/clean.csv",
                    "results/fit.json",
                ]
            }
        }
    }
    chain = get("results/metrics.json", yaml=yaml)
    assert [s["name"] for s in chain["stages"]] == ["analyze", "clean", "fit"]
    inputs = {i["path"]: i for i in chain["stages"][0]["inputs"]}
    assert inputs["data/downloaded"]["removed"]
    new = inputs["results/fit.json"]
    assert new["new"] and new["stage"] == "fit"
    # An output that isn't here, e.g., not pulled, is said to be missing
    chain = get("results/metrics.json", gone=("data/clean.csv",))
    analyze, clean = chain["stages"]
    assert clean["missing"] == ["data/clean.csv"]
    assert analyze["inputs"][0]["exists"]
    assert not analyze["inputs"][0]["on_disk"]
    # Without statuses, whether it's up to date isn't known
    assert get("results/metrics.json", statuses={})["up_to_date"] is None
    # A value cited from a notebook, from the stage that saves it
    chain = get("nbs/fit.ipynb", key="k")
    assert chain["value"] == 0.25
    assert [s["name"] for s in chain["stages"]] == ["fit", "clean"]
    # Something no stage makes has no stages, and no say on being current,
    # but says what reads it, or uses it as its source
    chain = get("data/downloaded/a.csv")
    assert chain["stages"] == [] and chain["up_to_date"] is None
    assert chain["origin"] == "Imported from https://x.org/d"
    assert chain["input_to_stages"] == ["analyze"]
    assert get("scripts/clean.py")["source_of"] == ["clean"]


def test_get_checkout_args(tmp_path):
    import json
    import os
    import sys

    from calkit.provenance import get_checkout_args

    project = tmp_path / "project"
    (project / "data").mkdir(parents=True)
    (project / "data" / "a.json").write_text('{"n": 1}')
    # A folder a stage makes, and one a .dvc file tracks, neither pulled,
    # with what each holds in the DVC cache
    manifest = [{"relpath": "x.csv", "md5": "1"}]
    cache = project / ".dvc" / "cache" / "files" / "md5" / "ab"
    cache.mkdir(parents=True)
    (cache / "cdef.dir").write_text(json.dumps(manifest))
    (project / "data" / "imp.dvc").write_text(
        "outs:\n- md5: abcdef.dir\n  path: imp\n"
    )
    (project / "dvc.lock").write_text(
        "schema: '2.0'\nstages:\n  make:\n    cmd: make\n    outs:\n"
        "    - path: figs\n      md5: abcdef.dir\n"
    )
    (project / "calkit.yaml").write_text("name: proj\n")
    pipeline = {
        "dvc_stages": {"make": {"cmd": "make", "outs": ["figs"]}},
        "lock_stage_statuses": {"make": {"status": "up-to-date"}},
        "frozen": ["make"],
    }
    args = get_checkout_args(str(project), pipeline)
    assert args["ck_info"]["name"] == "proj"
    assert args["dvc_yaml"] == {"stages": pipeline["dvc_stages"]}
    assert list(args["dvc_lock"]["stages"]) == ["make"]
    assert args["stage_statuses"] == pipeline["lock_stage_statuses"]
    assert args["frozen"] == {"make"}
    assert args["is_file"]("data/a.json") and args["is_dir"]("data")
    assert set(args["listdir"]("data")) == {"a.json", "imp.dvc"}
    assert args["read_bytes"]("data/a.json") == b'{"n": 1}'
    for path in ["figs/x.csv", "data/imp/x.csv"]:
        assert args["is_dvc_output"](path)
    for path in ["figs/typo.csv", "data/imp/typo.csv", "data/b.csv"]:
        assert not args["is_dvc_output"](path)
    # Nothing a symlink takes outside the project is read
    if sys.platform != "win32":
        (tmp_path / "secret.json").write_text("{}")
        os.symlink(tmp_path / "secret.json", project / "link.json")
        assert not args["is_file"]("link.json")
        with pytest.raises(ValueError, match="isn't in the project"):
            args["read_bytes"]("link.json")


def test_add_origin_and_add_creator():
    import copy

    from calkit.provenance import add_creator, add_origin

    url = {"url": "https://x.org/a"}
    person = {"name": "Pat", "email": "pat@example.com"}
    ck_info: dict = {
        "figures": [
            {"path": "./figures/a.png", "title": "A"},
            {"path": "figures/b.png", "stage": "plot"},
        ]
    }
    # A declared figure saying nothing of where it came from gets it, in a
    # copy
    before = copy.deepcopy(ck_info)
    ck_info, entry = add_origin(
        ck_info, "figures/a.png", imported_from={"url": "https://x.org/a"}
    )
    assert entry["imported_from"] == {"url": "https://x.org/a"}
    assert ck_info["figures"][0]["imported_from"] == entry["imported_from"]
    assert "misc" not in ck_info
    assert "imported_from" not in before["figures"][0]
    # Anything else is a misc artifact
    ck_info, _ = add_origin(
        ck_info, "drawings/c.svg", created_by=[person], title="C"
    )
    assert ck_info["misc"] == [
        {"path": "drawings/c.svg", "title": "C", "created_by": person}
    ]
    # Several people stay a list
    ck_info, _ = add_origin(
        ck_info, "drawings/g.svg", created_by=[person, {"email": "me@x.org"}]
    )
    assert ck_info["misc"].pop()["created_by"] == [
        person,
        {"email": "me@x.org"},
    ]
    for path, kwargs, error in [
        ("figures/b.png", {"imported_from": url}, "already declared"),
        ("figures/a.png", {"imported_from": url}, "already declared"),
        ("drawings/d.svg", {}, "who created it or where"),
        ("figures/d.png", {"created_by": [person]}, "can't be the origin"),
    ]:
        with pytest.raises(ValueError, match=error):
            add_origin(ck_info, path, **kwargs)
    # Who made a file, unless something already says, matched however its
    # path is written
    ck_info["misc"].append({"path": "./drawings/f.psd"})
    before = copy.deepcopy(ck_info)
    ck_info = add_creator(
        ck_info,
        ["drawings/c.svg", "drawings/e.psd", "drawings/f.psd"],
        {"email": "me@x.org"},
    )
    assert before["misc"][1] == {"path": "./drawings/f.psd"}
    assert ck_info["misc"][0]["created_by"] == person
    assert ck_info["misc"][1] == {
        "path": "./drawings/f.psd",
        "created_by": {"email": "me@x.org"},
    }
    assert ck_info["misc"][2] == {
        "path": "drawings/e.psd",
        "created_by": {"email": "me@x.org"},
    }
    assert len(ck_info["misc"]) == 3


def test_get_origin_suggestions(tmp_path):
    import json

    from calkit.provenance import get_origin_suggestions

    files = {
        "plot.py": "import matplotlib.pyplot as plt\nplt.savefig('figures/a.png')\n",
        "other.py": "import matplotlib.pyplot as plt\nplt.savefig('b.png')\n",
        "figures/a.png": "png",
        "paper/figures/a.png": "png",
        "paper/figures/c.png": "drawn",
        "drawings/c.pptx": "pptx",
        "drawings/c.txt": "notes",
    }
    notebook = {
        "cells": [
            {
                "cell_type": "code",
                "metadata": {},
                "outputs": [],
                "execution_count": None,
                "source": [
                    "import matplotlib.pyplot as plt\n",
                    "plt.savefig('paper/figures/a.png')",
                ],
            }
        ],
        "metadata": {"kernelspec": {"name": "python3", "language": "python"}},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    files["fit.ipynb"] = json.dumps(notebook)
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    paths = sorted(files)
    # What writes it first, then what writes the file it's a copy of
    assert get_origin_suggestions(
        "paper/figures/a.png", paths, wdir=str(tmp_path)
    ) == [
        {
            "kind": "notebook",
            "source": "fit.ipynb",
            "writes": "paper/figures/a.png",
        },
        {"kind": "script", "source": "plot.py", "writes": "figures/a.png"},
    ]
    # A drawing of the same name it's exported from
    assert get_origin_suggestions(
        "paper/figures/c.png", paths, wdir=str(tmp_path)
    ) == [{"kind": "exported", "source": "drawings/c.pptx"}]
    # Nothing for what nothing writes or has the name of
    assert get_origin_suggestions("x.png", paths, wdir=str(tmp_path)) == []

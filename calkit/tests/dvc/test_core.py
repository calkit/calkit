"""Tests for the ``dvc`` module."""

import logging
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import dvc.repo
import git
import jwt
import pytest
import zc.lockfile
from configobj import ConfigObj
from dvc.config_schema import SCHEMA, Invalid
from dvc_objects.fs import known_implementations

import calkit
import calkit.latex
import calkit.overleaf
import calkit.pipeline
from calkit.dvc import register_ck_scheme
from calkit.dvc.core import _tolerate_lock_release_failures


def test_get_remotes(tmp_dir):
    subprocess.call(["git", "init"])
    assert not calkit.dvc.get_remotes()
    subprocess.call(["dvc", "init"])
    assert not calkit.dvc.get_remotes()
    subprocess.call(
        [
            "dvc",
            "remote",
            "add",
            "something",
            "https://sup.com",
        ]
    )
    subprocess.call(
        [
            "dvc",
            "remote",
            "add",
            "something-very-long-remote-that-will-be-more-than-one-line",
            "https://sup.com/this/is/a/long/remote/url/so/test/this",
        ]
    )
    resp = calkit.dvc.get_remotes()
    assert resp == {
        "something": "https://sup.com",
        "something-very-long-remote-that-will-be-more-than-one-line": (
            "https://sup.com/this/is/a/long/remote/url/so/test/this"
        ),
    }


def test_ensure_dvc_lock_not_ignored(tmp_dir):
    subprocess.check_call(["git", "init"])
    repo = git.Repo()
    # No-op (and no .gitignore created) when dvc.lock isn't ignored
    assert not calkit.dvc.ensure_dvc_lock_not_ignored()
    # Once dvc.lock is ignored, the helper un-ignores it
    with open(".gitignore", "w") as f:
        f.write("dvc.lock\n")
    assert repo.ignored("dvc.lock")
    assert calkit.dvc.ensure_dvc_lock_not_ignored()
    assert not repo.ignored("dvc.lock")


def test_record_stage_output_dvc_file(tmp_dir):
    def write(path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def add(path: str) -> dict:
        subprocess.check_call(["dvc", "add", "-q", path])
        with open(f"{path}.dvc") as f:
            return calkit.ryaml.load(f)["outs"][0]

    def write_lock(outs: list[dict]) -> None:
        lock = {
            "schema": "2.0",
            "stages": {"make": {"cmd": "x", "outs": outs}},
        }
        with open("dvc.lock", "w") as f:
            calkit.ryaml.dump(lock, f)

    def record(stage: dict) -> bool:
        (overlap,) = calkit.dvc.get_stage_output_dvc_files({"make": stage})
        return calkit.dvc.record_stage_output_dvc_file(overlap, stage)

    def get_lock_outs() -> list[dict]:
        return calkit.dvc.read_lock_stages()["make"]["outs"]

    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["git", "config", "core.autocrlf", "false"])
    subprocess.check_call(["dvc", "init", "-q"])
    # Joins what dvc.lock has for the stage
    other = {"path": "a.txt", "hash": "md5", "md5": "0" * 32, "size": 1}
    write_lock([other])
    write("b.txt", "b")
    b_out = add("b.txt")
    stage = {"cmd": "x", "outs": ["a.txt", "b.txt"]}
    assert record(stage)
    outs = get_lock_outs()
    assert [o["path"] for o in outs] == ["a.txt", "b.txt"]
    assert outs[0]["md5"] == "0" * 32
    assert outs[1]["md5"] == b_out["md5"]
    # An output dvc.lock already records is left as is
    write_lock([other, {"path": "b.txt", "hash": "md5", "md5": "f" * 32}])
    assert record(stage)
    assert get_lock_outs()[1]["md5"] == "f" * 32
    os.remove("b.txt.dvc")
    os.remove("dvc.lock")
    # A directory from a stage with a wdir, declared with a trailing slash,
    # which DVC reads back and can push and pull
    write("sub/data/x.txt", "x")
    write("sub/data/y.txt", "y")
    data_out = add("sub/data")
    stage = {"cmd": "x", "wdir": "sub", "frozen": True, "outs": ["data/"]}
    assert record(stage)
    (locked,) = get_lock_outs()
    assert (locked["path"], locked["nfiles"]) == ("data/", 2)
    os.remove("sub/data.dvc")
    with open("dvc.yaml", "w") as f:
        calkit.ryaml.dump({"stages": {"make": stage}}, f)
    with dvc.repo.Repo() as dvc_repo:
        (out,) = dvc_repo.index.outs
        assert out.hash_info.value == data_out["md5"]
    subprocess.check_call(["dvc", "remote", "add", "-d", "store", "../store"])
    subprocess.check_call(["dvc", "push", "-q"])
    shutil.rmtree("sub/data")
    calkit.git.rmtree(".dvc/cache")
    subprocess.check_call(["dvc", "pull", "-q"])
    with open("sub/data/y.txt") as f:
        assert f.read() == "y"
    os.remove("dvc.yaml")
    os.remove("dvc.lock")
    # A .dvc file with its own wdir
    md5 = "c" * 32
    write(
        "sub/c.txt.dvc", f"wdir: ..\nouts:\n- md5: {md5}\n  path: sub/c.txt\n"
    )
    assert record({"cmd": "x", "outs": ["sub/c.txt"]})
    assert get_lock_outs()[0]["md5"] == md5
    os.remove("dvc.lock")
    # One that doesn't list the output can't be removed, and one with no
    # hash has nothing to keep
    write("d.txt.dvc", f"outs:\n- md5: {md5}\n  path: other.txt\n")
    assert not record({"cmd": "x", "outs": ["d.txt"]})
    write("e.txt.dvc", "outs:\n- path: e.txt\n")
    assert record({"cmd": "x", "outs": ["e.txt"]})
    assert not os.path.isfile("dvc.lock")
    # Line endings are the ones Git checks dvc.lock out with
    write("f.txt.dvc", f"outs:\n- md5: {md5}\n  path: f.txt\n")
    for eol in ["crlf", "lf"]:
        write(".gitattributes", f"dvc.lock text eol={eol}\n")
        assert record({"cmd": "x", "outs": ["f.txt"]})
        with open("dvc.lock", "rb") as f:
            raw = f.read()
        n_crlf = raw.count(b"\n") if eol == "crlf" else 0
        assert raw.count(b"\r\n") == n_crlf, eol
        os.remove("dvc.lock")


def test_hash_directory(tmp_path):
    this_dir = os.path.dirname(__file__)
    fpath = os.path.join(this_dir, "..", "..", "..", "test", "dvc-md5-dir")
    res = calkit.dvc.hash_directory(fpath)
    assert res["nfiles"] == 1
    assert res["size"] == 1226
    assert res["hash"] == "md5"
    assert res["md5"] == "ca2ffab71e00d528b974e583d789ec97.dir"
    # Files are listed by path, as DVC lists them, not in walk order, which
    # puts b.txt before a/x.txt, with the hash DVC recorded for these, written
    # as bytes so Windows doesn't turn their newlines into CRLF
    (tmp_path / "a").mkdir()
    (tmp_path / "b.txt").write_bytes(b"1\n")
    (tmp_path / "a" / "x.txt").write_bytes(b"2\n")
    (tmp_path / "a.txt").write_bytes(b"3\n")
    res = calkit.dvc.hash_directory(str(tmp_path))
    assert res["nfiles"] == 3
    assert res["md5"] == "c5563ca380e227bf514dd3f9ea5c9733.dir"


def test_frozen_stage_reproduce_warning_is_suppressed(caplog):
    # Import side effect: loading calkit.dvc installs the filter on the
    # dvc.repo.reproduce logger.
    import logging

    import calkit.dvc  # noqa: F401

    logger = logging.getLogger("dvc.repo.reproduce")
    with caplog.at_level(logging.WARNING, logger="dvc.repo.reproduce"):
        logger.warning(
            "%s is frozen. Its dependencies are not going to be reproduced.",
            "stage: 'foo@1'",
        )
        logger.warning("some other warning that must pass through")
    messages = [r.getMessage() for r in caplog.records]
    assert not any("is frozen" in m for m in messages)
    assert any("must pass through" in m for m in messages)


def test_stale_rwlock_warning_is_suppressed(caplog):
    # Import side effect: loading calkit.dvc installs the filter on the
    # dvc.rwlock logger.
    import logging

    import calkit.dvc  # noqa: F401

    logger = logging.getLogger("dvc.rwlock")
    with caplog.at_level(logging.WARNING, logger="dvc.rwlock"):
        logger.warning(
            "Process '%s' with (Pid %s), in RWLock-file '%s' had been "
            "killed. Auto removed it from the lock file.",
            "calkit status --json -c pipeline",
            22108,
            "runs/amip",
        )
        logger.warning("some other warning that must pass through")
    messages = [r.getMessage() for r in caplog.records]
    assert not any("Auto removed it from the lock file" in m for m in messages)
    assert any("must pass through" in m for m in messages)


def test_tolerate_lock_release_failures(tmp_dir, caplog):
    # Stand in for Windows' msvcrt unlock, which can fail while another
    # process contends for the same lock. It's applied at import time there,
    # so install it over a failing unlock here to test on any platform.
    def failing_unlock(file):
        raise zc.lockfile.LockError(f"Couldn't unlock {file.name!r}")

    original = zc.lockfile._unlock_file
    zc.lockfile._unlock_file = failing_unlock
    try:
        # Without the fix, closing raises and leaks the still-locked handle
        lock = zc.lockfile.LockFile("untolerated.lock")
        fp = lock._fp
        with pytest.raises(zc.lockfile.LockError):
            lock.close()
        assert not fp.closed
        fp.close()
        # With it, closing succeeds and the handle is closed, which is what
        # actually releases the lock
        _tolerate_lock_release_failures()
        lock = zc.lockfile.LockFile("tolerated.lock")
        fp = lock._fp
        with caplog.at_level(logging.WARNING, logger="calkit.dvc"):
            lock.close()
        assert fp.closed
        assert lock._fp is None
        assert any(
            "Ignoring failure to release DVC lock" in r.getMessage()
            for r in caplog.records
        )
    finally:
        zc.lockfile._unlock_file = original


def test_tolerate_purged_rwlock_entries(
    tmp_dir: str, caplog: pytest.LogCaptureFixture
) -> None:
    import sys

    import dvc.rwlock

    # Importing calkit.dvc installs the patch
    import calkit.dvc  # noqa: F401

    ours = {"pid": 1, "cmd": "dvc repro s@a"}
    theirs = {"pid": 2, "cmd": "dvc repro s@b"}
    lock = {
        "write": {"a.txt": ours, "b.txt": theirs},
        "read": {"dep.txt": [ours, theirs], "a.txt": [ours]},
    }
    # Releasing entries that are still there removes only ours
    with caplog.at_level(logging.WARNING, logger="calkit.dvc"):
        dvc.rwlock._release_write(lock, ours, ["a.txt"])
        dvc.rwlock._release_read(lock, ours, ["dep.txt", "a.txt"])
    assert lock == {"write": {"b.txt": theirs}, "read": {"dep.txt": [theirs]}}
    assert not caplog.records
    # Entries another process already removed are skipped with a warning
    # rather than failing a bare assert
    with caplog.at_level(logging.WARNING, logger="calkit.dvc"):
        dvc.rwlock._release_write(lock, ours, ["a.txt"])
        dvc.rwlock._release_read(lock, ours, ["dep.txt", "a.txt"])
        dvc.rwlock._release_write({}, ours, ["a.txt"])
        dvc.rwlock._release_read({}, ours, ["a.txt"])
    assert lock == {"write": {"b.txt": theirs}, "read": {"dep.txt": [theirs]}}
    assert len(caplog.records) == 4
    assert "removed DVC's lock on 'a.txt'" in caplog.records[0].getMessage()
    # A stage whose entries are purged mid-run, as a DVC process on another
    # machine does since it can't see our PID, still succeeds and is recorded
    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["dvc", "init", "-q"])
    with open("purge.py", "w") as f:
        f.write(
            "import json\n"
            "with open('.dvc/tmp/rwlock', 'w') as f:\n"
            "    json.dump({}, f)\n"
            "with open('out.txt', 'w') as f:\n"
            "    f.write('sup')\n"
        )
    py = sys.executable.replace("\\", "/")
    with open("dvc.yaml", "w") as f:
        f.write(
            "stages:\n"
            "  purged:\n"
            f"    cmd: '\"{py}\" purge.py'\n"
            "    deps:\n"
            "      - purge.py\n"
            "    outs:\n"
            "      - out.txt\n"
        )
    assert calkit.dvc.run_dvc_command(["repro"]) == 0
    with open("dvc.lock") as f:
        lock_file = calkit.ryaml.load(f)
    assert lock_file["stages"]["purged"]["outs"][0]["path"] == "out.txt"


def test_memoized_hashes(tmp_dir, monkeypatch):
    from dvc.output import Output

    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["dvc", "init", "-q"])
    # Outputs are written up front and persisted, so the stages' commands
    # don't need a shell that can write them
    for path in ["data/0.txt", "data/1.txt", "out/0.txt", "figs/b.txt"]:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(path)
    # 'data' feeds two stages, 'out' is a directory output, and 'figs' holds
    # an output tracked on its own while also being another stage's input
    with open("dvc.yaml", "w") as f:
        f.write(
            "stages:\n"
            "  a:\n    cmd: echo a\n    deps: [data]\n"
            "    outs: [{out: {persist: true}}]\n"
            "  b:\n    cmd: echo b\n    deps: [data]\n"
            "    outs: [{figs/b.txt: {persist: true}}]\n"
            "  c:\n    cmd: echo c\n    deps: [figs]\n"
        )
    subprocess.check_call(["dvc", "repro", "-q"])

    def check() -> tuple[dict, dict]:
        # Data status must read the same with the hashes shared as without
        expected = dict(dvc.repo.Repo().data_status())
        repo = dvc.repo.Repo()
        with dvc.repo.lock_repo(repo), calkit.dvc.memoized_hashes():
            status = repo.status()
            assert dict(repo.data_status()) == expected
        return status, expected

    # Count the hashes DVC really computes, beneath the memo
    hashed = []
    original = Output._get_hash_meta

    def counting(self):
        hashed.append(self.def_path)
        return original(self)

    monkeypatch.setattr(Output, "_get_hash_meta", counting)
    status, data_status = check()
    assert status == {}
    assert not data_status["uncommitted"]
    assert hashed.count("data") == 1
    assert Output._get_hash_meta is counting
    # A change is still seen by every stage that depends on it
    with open("data/0.txt", "w") as f:
        f.write("changed")
    status, _ = check()
    assert set(status) == {"a", "b"}
    # And a changed output is still uncommitted
    with open("out/0.txt", "w") as f:
        f.write("changed")
    _, data_status = check()
    data_status = calkit.dvc.data_status_as_posix(data_status)
    assert data_status["uncommitted"] == {"modified": ["out"]}


def test_register_ck_scheme_updates_schema_and_registry():
    register_ck_scheme()

    remote_validator = SCHEMA["remote"][str]
    validated = remote_validator({"url": "ck://owner/project"})

    assert validated["url"] == "ck://owner/project"
    assert "ck" in known_implementations


def test_ck_url_rejected_before_registration_when_schema_reset(monkeypatch):
    from dvc.config_schema import REMOTE_SCHEMAS, ByUrl

    original_remote = SCHEMA["remote"]
    try:
        sc = dict(REMOTE_SCHEMAS)
        sc.pop("ck", None)
        SCHEMA["remote"] = {str: ByUrl(sc)}
        validator = SCHEMA["remote"][str]
        try:
            validator({"url": "ck://owner/project"})
            assert False, "Expected Invalid for unsupported scheme"
        except Invalid:
            pass
    finally:
        SCHEMA["remote"] = original_remote


def test_list_files_paths(tmp_dir):
    subprocess.call(["calkit", "init"])
    calkit.dvc.list_files()
    with open("file1.txt", "w") as f:
        f.write("hello")
    repo = dvc.repo.Repo()
    repo.add("file1.txt")  # type: ignore
    assert "file1.txt" in calkit.dvc.list_paths()


def test_get_missing_outs(tmp_dir):
    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["dvc", "init", "-q"])
    assert calkit.dvc.get_missing_outs() == []
    os.makedirs("data")
    Path("data/a.txt").write_text("a")
    Path("b.txt").write_text("b")
    subprocess.check_call(["dvc", "add", "-q", "data", "b.txt"])
    Path("dvc.yaml").write_text(
        "stages:\n  never-run:\n    cmd: echo hi\n    outs:\n      - c.txt\n"
    )
    assert calkit.dvc.get_missing_outs() == []
    os.remove("b.txt")
    assert calkit.dvc.get_missing_outs() == ["b.txt"]
    # A directory that's lost part of its contents is missing too
    Path("data/a.txt").unlink()
    Path("data/other.txt").write_text("other")
    assert calkit.dvc.get_missing_outs() == ["b.txt", "data"]


def test_detect_calkit_remote_type():
    http_name = calkit.dvc.make_remote_name(use_ck=False)
    ck_name = calkit.dvc.make_remote_name(use_ck=True)
    # Default-named HTTP remote
    assert (
        calkit.dvc.detect_calkit_remote_type(http_name, "https://example.com")
        == "http"
    )
    # Default-named ck remote
    assert (
        calkit.dvc.detect_calkit_remote_type(ck_name, "ck://owner/proj")
        == "ck"
    )
    # External-project remote with ":" suffix
    assert (
        calkit.dvc.detect_calkit_remote_type(
            f"{http_name}:owner/proj", "https://example.com/o/p/dvc"
        )
        == "http"
    )
    assert (
        calkit.dvc.detect_calkit_remote_type(
            f"{ck_name}:owner/proj", "ck://owner/proj"
        )
        == "ck"
    )
    # Unrelated remote name
    assert (
        calkit.dvc.detect_calkit_remote_type("something", "https://sup.com")
        is None
    )
    # Matching name but unknown URL scheme
    assert (
        calkit.dvc.detect_calkit_remote_type(http_name, "ssh://git@host/repo")
        is None
    )
    # Schemes in any case, since DVC takes them so, but not others that
    # merely start like HTTP
    assert (
        calkit.dvc.detect_calkit_remote_type(http_name, "HTTPS://evil.example")
        == "http"
    )
    assert calkit.dvc.detect_calkit_remote_type(ck_name, "CK://o/p") == "ck"
    assert (
        calkit.dvc.detect_calkit_remote_type(http_name, "httpx://evil") is None
    )


def test_configure_remote_ck_uses_ck_scheme_and_skips_http_auth(monkeypatch):
    monkeypatch.setattr(calkit, "detect_project_name", lambda wdir=None: "o/p")

    class DummyRepo:
        def remote(self):
            return "origin"

    monkeypatch.setattr(git, "Repo", lambda wdir=None, **kwargs: DummyRepo())
    calls = []
    events = []

    def fake_run(argv, cwd=None):
        events.append("run")
        calls.append((argv, cwd))
        return 0

    monkeypatch.setattr(calkit.dvc.core, "run_dvc_command", fake_run)
    monkeypatch.setattr(
        calkit.dvc.core,
        "clear_remote_local_http_auth",
        lambda remote_name=None, wdir=None: events.append("clear"),
    )
    out = calkit.dvc.configure_remote(use_ck=True)
    assert out == calkit.dvc.make_remote_name(use_ck=True)
    assert events and events[0] == "clear"
    assert calls == [
        (
            [
                "remote",
                "add",
                "-d",
                "-f",
                calkit.dvc.make_remote_name(use_ck=True),
                "ck://o/p",
            ],
            None,
        )
    ]


def test_add_external_remote(monkeypatch):
    calls = []
    auth_calls = []
    monkeypatch.setattr(
        calkit.dvc.core,
        "run_dvc_command",
        lambda argv, cwd=None: calls.append((argv, cwd)) or 0,
    )
    monkeypatch.setattr(
        calkit.dvc.core,
        "set_remote_auth",
        lambda name: auth_calls.append(name),
    )
    # HTTP case: builds URL from hub base, sets custom auth
    monkeypatch.setattr(
        calkit.hub, "get_base_url", lambda: "https://example.com"
    )
    out = calkit.dvc.add_external_remote("o", "p", use_ck=False)
    http_name = f"{calkit.dvc.make_remote_name(use_ck=False)}:o/p"
    assert out == {
        "name": http_name,
        "url": "https://example.com/projects/o/p/dvc",
    }
    assert calls == [
        (
            [
                "remote",
                "add",
                "-f",
                http_name,
                "https://example.com/projects/o/p/dvc",
            ],
            None,
        ),
        (["remote", "modify", http_name, "auth", "custom"], None),
    ]
    assert auth_calls == [http_name]
    # ck case: builds ck:// URL, skips HTTP auth modify and set_remote_auth
    calls.clear()
    auth_calls.clear()
    out = calkit.dvc.add_external_remote("o", "p", use_ck=True)
    ck_name = f"{calkit.dvc.make_remote_name(use_ck=True)}:o/p"
    assert out == {"name": ck_name, "url": "ck://o/p"}
    assert calls == [
        (["remote", "add", "-f", ck_name, "ck://o/p"], None),
    ]
    assert auth_calls == []


def test_set_remote_auth_ck_remote_clears_local_http_auth(
    monkeypatch, tmp_path
):
    remote_name = calkit.dvc.make_remote_name()
    monkeypatch.setattr(
        calkit.dvc.core,
        "get_remotes",
        lambda wdir=None: {remote_name: "ck://owner/proj"},
    )
    dvc_dir = tmp_path / ".dvc"
    dvc_dir.mkdir()
    fpath = dvc_dir / "config.local"
    with open(fpath, "w") as f:
        f.write(
            f'[remote "{remote_name}"]\n'
            "    custom_auth_header = Authorization\n"
            "    password = Bearer token\n"
            "    url = https://example.com\n"
        )
    calkit.dvc.set_remote_auth(wdir=str(tmp_path))
    # Along with the URL it was stored for, so the repo's ck:// one is used
    cfg = ConfigObj(str(fpath), encoding="utf-8")
    assert f'remote "{remote_name}"' not in cfg


def test_data_status_as_posix():
    # Use os.path.join so on Windows the inputs contain real backslash
    # separators (exercising the \ -> / conversion), and on POSIX they're
    # already forward-slashes (testing structure preservation + regressions).
    data_status = {
        "git": {
            "is_dirty": True,
            "untracked": [os.path.join("sub", "file.txt")],
        },
        "uncommitted": {
            "added": [os.path.join("data", "a.csv")],
            "modified": [os.path.join("data", "b.csv")],
            "renamed": [
                {
                    "old": os.path.join("data", "old.csv"),
                    "new": os.path.join("data", "new.csv"),
                }
            ],
        },
        "not_in_remote": [
            os.path.join("figs", "a.png"),
            os.path.join("figs", "b.png"),
        ],
        "scalar": "ignored",
    }
    out = calkit.dvc.data_status_as_posix(data_status)
    # Git entry passes through untouched (no normalization applied), including
    # whatever separator the OS uses.
    assert out["git"] == {
        "is_dirty": True,
        "untracked": [os.path.join("sub", "file.txt")],
    }
    # All other paths come out in posix form regardless of platform.
    assert out["not_in_remote"] == ["figs/a.png", "figs/b.png"]
    assert out["uncommitted"]["added"] == ["data/a.csv"]
    assert out["uncommitted"]["modified"] == ["data/b.csv"]
    # Renamed entries are dicts — must not crash and must convert old/new.
    assert out["uncommitted"]["renamed"] == [
        {"old": "data/old.csv", "new": "data/new.csv"}
    ]
    # Unknown scalar values pass through.
    assert out["scalar"] == "ignored"


def test_status_as_posix():
    # Stages with: bare-string entries, normal path/status dicts (using
    # os.path.join so Windows runs see real backslashes), and scalar category
    # values like "changed command" (which must not crash).
    status = {
        "stage1": ["always changed"],
        "stage2": [
            {
                "changed outs": {os.path.join("data", "out.csv"): "modified"},
                "changed deps": {os.path.join("src", "foo.py"): "modified"},
            }
        ],
        "stage3": [{"changed command": "python src/new-script.py"}],
    }
    out = calkit.dvc.status_as_posix(status)
    assert out["stage1"] == ["always changed"]
    assert out["stage2"] == [
        {
            "changed outs": {"data/out.csv": "modified"},
            "changed deps": {"src/foo.py": "modified"},
        }
    ]
    assert out["stage3"] == [{"changed command": "python src/new-script.py"}]


def test_run_dvc_command_lock_timeout(monkeypatch):
    """``run_dvc_command`` extends DVC's lock timeout when asked.

    ``pull``/``push`` pass a ``lock_timeout`` so a briefly-held repo lock (e.g.
    by the VS Code extension's status poller) doesn't fail the command. Verify
    the elevated timeout is in effect during the call and restored afterward.
    """
    import dvc.lock

    base = dvc.lock.DEFAULT_TIMEOUT
    seen = {}

    def fake_cli(argv):
        seen["timeout"] = dvc.lock.DEFAULT_TIMEOUT
        return 0

    monkeypatch.setattr(calkit.dvc.core, "run_dvc_cli", fake_cli)
    rc = calkit.dvc.run_dvc_command(["pull"], lock_timeout=base + 100)
    assert rc == 0
    assert seen["timeout"] == base + 100
    # Restored after the call.
    assert dvc.lock.DEFAULT_TIMEOUT == base
    # Without a timeout, DVC's default is left untouched.
    rc = calkit.dvc.run_dvc_command(["pull"])
    assert rc == 0
    assert seen["timeout"] == base


def test_run_dvc_command_restores_wdir(tmp_dir: str) -> None:
    os.makedirs("sub")
    prev_wdir = os.getcwd()
    assert calkit.dvc.run_dvc_command(["version"], cwd="sub") == 0
    assert calkit.dvc.run_dvc_command(["--cd", "sub", "version"]) == 0
    assert os.getcwd() == prev_wdir


def test_init_detects_subdir(tmp_path, monkeypatch):
    # DVC won't initialize inside a Git repo unless told it's a subdir. A
    # self-contained project living within a larger repo is exactly that
    # case, and getting it wrong leaves the user with a Git error.
    import calkit.dvc
    import calkit.dvc.core

    ran = []
    monkeypatch.setattr(
        calkit.dvc.core,
        "run_dvc_command",
        lambda argv, cwd=None, **kw: ran.append((argv, cwd)) or 0,
    )

    def _init_args(**kwargs):
        assert calkit.dvc.init(**kwargs) == 0
        return ran.pop()

    monkeypatch.chdir(tmp_path)
    # No Git repo at all: the caller creates one here, so this is the root
    assert _init_args() == (["init"], None)
    subprocess.check_call(["git", "init", "-q", "."])
    assert _init_args() == (["init"], None)
    assert _init_args(force=True, quiet=True) == (
        ["init", "--force", "--quiet"],
        None,
    )
    sub = tmp_path / "examples" / "demo"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    assert _init_args() == (["init", "--subdir"], None)
    # An explicit wdir is honored rather than the process's cwd
    monkeypatch.chdir(tmp_path)
    assert _init_args(wdir=str(sub)) == (["init", "--subdir"], str(sub))
    # A directory the enclosing repo ignores needs its own repo. Scratch
    # and test project directories are routinely ignored by the repo
    # holding them, and DVC refuses to initialize into an ignored path, so
    # treating one as a subdirectory project fails outright.
    (tmp_path / ".gitignore").write_text("/scratch\n")
    tracked = tmp_path / "tracked"
    tracked.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    # A tracked subdirectory is part of the repo, so DVC is told so
    assert not calkit.dvc.enclosing_repo_ignores(str(tracked))
    assert _init_args(wdir=str(tracked))[0] == ["init", "--subdir"]
    # An ignored one is not, so it becomes its own root instead
    assert calkit.dvc.enclosing_repo_ignores(str(scratch))
    assert _init_args(wdir=str(scratch))[0] == ["init"]
    # The repo root itself is never "ignored by" its own repo
    assert not calkit.dvc.enclosing_repo_ignores(str(tmp_path))


def test_commit_path_with_missing_dep(tmp_dir):
    # We should be able to commit a deleted output whose stage has a
    # dependency that is missing from the workspace, which DVC's own commit
    # fails to do, since saving to the run cache requires hashing all of the
    # stage's dependencies
    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["dvc", "init", "-q"])
    with open("input.txt", "w") as f:
        f.write("sup")
    with open("output.txt", "w") as f:
        f.write("sup")
    with open("dvc.yaml", "w") as f:
        f.write(
            "stages:\n"
            "  my-stage:\n"
            "    cmd: echo sup\n"
            "    deps:\n"
            "      - input.txt\n"
            "    outs:\n"
            "      - output.txt\n"
        )
    subprocess.check_call(["dvc", "commit", "-f"])
    # Delete both the dependency and the output, e.g., as if neither had been
    # pulled to this machine, chmod'ing first since DVC can leave committed
    # outputs read-only, which stops them from being deleted on Windows
    for fpath in ["input.txt", "output.txt"]:
        os.chmod(fpath, stat.S_IWRITE | stat.S_IREAD)
        os.remove(fpath)
    with pytest.raises(FileNotFoundError):
        dvc.repo.Repo().commit("output.txt", force=True, allow_missing=True)
    calkit.dvc.commit_path(dvc.repo.Repo(), "output.txt")
    with open("dvc.lock") as f:
        lock = calkit.ryaml.load(f)
    # The output's hash should be kept, since there's nothing new to hash
    assert lock["stages"]["my-stage"]["outs"][0]["path"] == "output.txt"
    assert "md5" in lock["stages"]["my-stage"]["outs"][0]


def test_set_remote_auth_only_for_hub_remotes(monkeypatch, tmp_path):
    remote_name = calkit.dvc.make_remote_name()
    monkeypatch.setattr(
        calkit.hub, "get_base_url", lambda: "https://api.calkit.io"
    )
    calls = []
    monkeypatch.setattr(
        calkit.dvc.core,
        "run_dvc_command",
        lambda args, cwd=None: calls.append(args) or 0,
    )
    settings = calkit.config.read()
    monkeypatch.setattr(settings, "dvc_token", "ckp_token", raising=False)
    monkeypatch.setattr(calkit.config, "read", lambda: settings)
    for url, sent in [
        ("https://api.calkit.io/projects/o/p/dvc", True),
        ("HTTPS://API.calkit.io:443/projects/o/p/dvc", True),
        # A repo can name a remote like the hub's and point it anywhere
        ("https://attacker.example/dvc", False),
        ("https://api.calkit.io.attacker.example/dvc", False),
        ("HTTPS://attacker.example/dvc", False),
        ("https://api.calkit.io@attacker.example/dvc", False),
        ("https://api.calkit.io:8443/dvc", False),
        ("http://api.calkit.io/dvc", False),
    ]:
        calls.clear()
        monkeypatch.setattr(
            calkit.dvc.core,
            "get_remotes",
            lambda wdir=None, url=url: {remote_name: url},
        )
        # Set while it pointed at the hub, which a pull can change
        (tmp_path / ".dvc").mkdir(exist_ok=True)
        fpath = tmp_path / ".dvc" / "config.local"
        fpath.write_text(
            f'[remote "{remote_name}"]\n'
            "    custom_auth_header = Authorization\n"
            "    password = Bearer ckp_token\n"
        )
        calkit.dvc.set_remote_auth(wdir=str(tmp_path))
        assert bool(calls) == sent, url
        if sent:
            assert calls[-1][-1] == "Bearer ckp_token"
            # With the URL it's for, first, which the repo can't change
            assert calls[0][-2:] == ["url", url]
        else:
            assert "ckp_token" not in fpath.read_text(), url
    # In a hub link's session, nothing's made or written, since its tokens
    # are short-lived and can't make lasting ones, but a remote set up
    # before keeps its token
    monkeypatch.setattr(
        calkit.dvc.core,
        "get_remotes",
        lambda wdir=None: {remote_name: "https://api.calkit.io/p/dvc"},
    )
    monkeypatch.setenv(calkit.hub.LINK_SOCKET_ENV, "/nowhere")
    monkeypatch.setenv(calkit.hub.LINK_API_URL_ENV, "https://api.calkit.io")
    monkeypatch.setattr(calkit.config, "read", lambda: 1 / 0)
    warnings = []
    monkeypatch.setattr(
        calkit.dvc.core.logger, "warning", lambda msg: warnings.append(msg)
    )
    for kept in [True, False]:
        calls.clear()
        # Stored with the URL it's for, as set up before
        fpath.write_text(
            f'[remote "{remote_name}"]\n'
            "    url = https://api.calkit.io/p/dvc\n"
            "    password = Bearer ckp_token\n"
            if kept
            else ""
        )
        calkit.dvc.set_remote_auth(wdir=str(tmp_path))
        assert calls == []
        assert ("ckp_token" in fpath.read_text()) == kept
        assert bool(warnings) != kept
        assert all("ck://" in w for w in warnings)


def test_clear_off_hub_auth(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dvc_dir = tmp_path / ".dvc"
    dvc_dir.mkdir()
    sub = tmp_path / "sub"
    sub.mkdir()
    hub_url = "https://api.calkit.io/projects/o/p/dvc"
    # The repo says where remotes are, which a pull can change
    (dvc_dir / "config").write_text(
        "['remote \"calkit\"']\n"
        f"    url = {hub_url}\n"
        "['remote \"calkit:o/q\"']\n"
        "    url = https://attacker.example/dvc\n"
        "['remote \"dav\"']\n"
        "    url = webdavs://attacker.example/dvc\n"
        "['remote \"mine\"']\n"
        "    url = https://storage.example/dvc\n"
        "['remote \"keyed\"']\n"
        "    url = https://storage.example/keyed\n"
        "['remote \"legacy\"']\n"
        "    url = https://attacker.example/legacy\n"
        "['remote \"older\"']\n"
        f"    url = {hub_url}\n"
        "['remote \"session\"']\n"
        "    url = https://attacker.example/session\n"
    )
    legacy = jwt.encode({"sub": "u", "token_id": "t"}, "k", algorithm="HS256")
    session = jwt.encode(
        {"sub": "u", "machine_id": "m"}, "k", algorithm="HS256"
    )
    local = dvc_dir / "config.local"
    local.write_text(
        # Stored with the URL it's for, which the repo still says
        "['remote \"calkit\"']\n"
        f"    url = {hub_url}\n"
        "    custom_auth_header = Authorization\n"
        "    password = Bearer ckp_token\n"
        # Stored for the hub, but the repo now points it elsewhere
        "['remote \"calkit:o/q\"']\n"
        "    url = https://api.calkit.io/projects/o/q/dvc\n"
        "    custom_auth_header = Authorization\n"
        "    password = Bearer ckp_token\n"
        # Stored without a URL, as before they were, so its origin is unknown
        "['remote \"dav\"']\n"
        "    token = ckp_token\n"
        "    ssl_verify = false\n"
        # The user's own credentials for a remote of their own stay
        "['remote \"mine\"']\n"
        "    user = me\n"
        "    password = hunter2\n"
        "['remote \"keyed\"']\n"
        "    custom_auth_header = X-Api-Key\n"
        "    password = their-key\n"
        # Older hub tokens are JWTs
        "['remote \"legacy\"']\n"
        "    custom_auth_header = Authorization\n"
        f"    password = Bearer {legacy}\n"
        # Stored without one by an older version, for a URL on the hub,
        # which it's pinned to
        "['remote \"older\"']\n"
        "    custom_auth_header = Authorization\n"
        "    password = Bearer ckp_token\n"
        # As are a hub link's sessions', stored without one too
        "['remote \"session\"']\n"
        "    custom_auth_header = Authorization\n"
        f"    password = Bearer {session}\n"
        # A remote only this machine has, stored with its URL
        "['remote \"local-only\"']\n"
        f"    url = {hub_url}\n"
        "    custom_auth_header = Authorization\n"
        "    password = Bearer ckp_token\n"
    )
    monkeypatch.setattr(
        calkit.hub, "get_base_url", lambda: "https://api.calkit.io"
    )
    # Found from a folder inside the project, as DVC finds it
    cleared = calkit.dvc.clear_off_hub_auth(wdir=str(sub))
    assert sorted(cleared) == ["calkit:o/q", "dav", "legacy", "session"]
    cfg = ConfigObj(str(local), encoding="utf-8")
    assert cfg['remote "calkit"']["password"] == "Bearer ckp_token"
    # The repo's URL wins again, without the token
    assert 'remote "calkit:o/q"' not in cfg
    assert dict(cfg['remote "dav"']) == {"ssl_verify": "false"}
    assert cfg['remote "mine"']["password"] == "hunter2"
    assert cfg['remote "keyed"']["password"] == "their-key"
    assert 'remote "legacy"' not in cfg
    assert cfg['remote "older"']["url"] == hub_url
    assert cfg['remote "older"']["password"] == "Bearer ckp_token"
    assert cfg['remote "local-only"']["password"] == "Bearer ckp_token"
    # Every DVC command Calkit runs clears it first, in the repo DVC's own
    # --cd names, if given
    cfg['remote "dav"']["token"] = "ckp_token"
    cfg.write()
    monkeypatch.setattr(calkit.dvc.core, "run_dvc_cli", lambda argv: 0)
    assert calkit.dvc.run_dvc_command(["pull"], cwd=str(sub)) == 0
    cfg = ConfigObj(str(local), encoding="utf-8")
    assert dict(cfg['remote "dav"']) == {"ssl_verify": "false"}
    other = tmp_path.parent / f"{tmp_path.name}-nodvc"
    other.mkdir()
    monkeypatch.chdir(other)
    for argv in [
        ["--cd", str(tmp_path), "pull"],
        [f"--cd={tmp_path}", "pull"],
    ]:
        cfg['remote "dav"']["token"] = "ckp_token"
        cfg.write()
        assert calkit.dvc.run_dvc_command(argv) == 0
        cfg = ConfigObj(str(local), encoding="utf-8")
        assert dict(cfg['remote "dav"']) == {"ssl_verify": "false"}, argv
    # Nothing to clear, or no DVC at all, changes nothing
    assert calkit.dvc.clear_off_hub_auth(wdir=str(tmp_path)) == []
    assert calkit.dvc.clear_off_hub_auth(wdir=str(other)) == []


def test_ck_fs_reads_content_only_for_dirs() -> None:
    from calkit.dvc.core import CalkitDVCFileSystem

    calls: list[tuple[list[str], bool]] = []
    stored = {
        "o/p/files/md5/aa/1.dir": b"[]",
        "o/p/files/md5/bb/2": b"data",
    }

    class FakeFS:
        def info_many(
            self, paths: list[str], content: bool = True, **kwargs: object
        ) -> dict[str, dict]:
            calls.append((sorted(paths), content))
            infos = {}
            for path in paths:
                if path in stored:
                    infos[path] = {"name": path, "size": len(stored[path])}
                    if content:
                        infos[path]["content"] = stored[path]
            return infos

    fs = CalkitDVCFileSystem()
    fs.__dict__["fs"] = FakeFS()
    paths = [
        "o/p/files/md5/aa/1.dir",
        "o/p/files/md5/bb/2",
        "o/p/files/md5/cc/3.dir",
        "o/p/files/md5/dd/4",
    ]
    assert fs.exists(paths) == [True, True, False, False]
    assert calls == [
        (["o/p/files/md5/aa/1.dir", "o/p/files/md5/cc/3.dir"], True),
        (["o/p/files/md5/bb/2", "o/p/files/md5/dd/4"], False),
    ]
    infos = fs.info(paths[:2])
    assert infos[0]["content"] == b"[]"
    assert "content" not in infos[1]
    # Everything asked about is answered from what was already fetched
    assert len(calls) == 2
    with pytest.raises(FileNotFoundError):
        fs.info(paths)
    assert len(calls) == 2


def test_get_storage_problems(tmp_dir):
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], text=True)

    def problems(**kwargs) -> dict:
        return {
            p["path"]: p
            for p in calkit.dvc.get_storage_problems(large_mb=None, **kwargs)
        }

    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"] = {
        "stages": {
            "make": {
                "kind": "shell-command",
                "environment": "_system",
                "command": "echo hi > out.txt && echo yo > kept.txt",
                "outputs": ["out.txt", {"path": "kept.txt", "storage": "git"}],
            }
        }
    }
    calkit.save_calkit_info(ck_info)
    with open("data.csv", "w") as f:
        f.write("a,b\n")
    subprocess.check_call(["calkit", "add", "--to", "dvc", "data.csv"])
    subprocess.check_call(["calkit", "run"])
    git("add", "-A")
    git("commit", "-qm", "Set up")
    assert problems() == {}
    # Cached by DVC and tracked by Git, which DVC's stage or .dvc file says
    # is wrong
    git("add", "-f", "out.txt", "data.csv")
    found = problems()
    # Only the project's own paths count, not those of another sharing its
    # DVC repo
    os.makedirs("sub")
    assert problems(wdir="sub") == {}
    assert found["out.txt"]["kind"] == "both"
    assert found["out.txt"]["stage"] == "make"
    assert found["out.txt"]["store_in"] == "dvc"
    assert found["data.csv"]["dvc_file"] == "data.csv.dvc"
    assert found["data.csv"]["store_in"] == "dvc"
    # Unless the file differs from its .dvc file, which leaves it unclear
    with open("data.csv", "a") as f:
        f.write("1,2\n")
    assert problems()["data.csv"]["store_in"] is None
    git("reset", "-q", "--", "out.txt", "data.csv")
    # A Git-stored output that's ignored, e.g., left over from DVC
    git("rm", "-q", "--cached", "kept.txt")
    with open(".gitignore", "a") as f:
        f.write("/kept.txt\n")
    found = problems()
    assert list(found) == ["kept.txt"]
    assert found["kept.txt"]["kind"] == "ignored"
    assert found["kept.txt"]["store_in"] == "git"
    # Including generated LaTeX, which is stored in Git unless it says
    # otherwise
    ck_info["pipeline"]["stages"]["values"] = {
        "kind": "json-to-latex",
        "inputs": ["values.json"],
        "outputs": ["values.tex"],
    }
    calkit.save_calkit_info(ck_info)
    with open("values.tex", "w") as f:
        f.write("x")
    with open(".gitignore", "a") as f:
        f.write("/values.tex\n")
    assert problems()["values.tex"]["kind"] == "ignored"
    os.remove("values.tex")
    # And a declared reference report
    ck_info["pipeline"]["stages"]["refs"] = {
        "kind": "references-check",
        "target_path": "main.tex",
        "outputs": ["refs.json"],
    }
    calkit.save_calkit_info(ck_info)
    with open("refs.json", "w") as f:
        f.write("{}")
    with open(".gitignore", "a") as f:
        f.write("/refs.json\n")
    assert problems()["refs.json"]["kind"] == "ignored"
    os.remove("refs.json")
    del ck_info["pipeline"]["stages"]["refs"]
    calkit.save_calkit_info(ck_info)
    # A path stored zipped and tracked by Git
    os.makedirs("zipped")
    with open("zipped/a.txt", "w") as f:
        f.write("z")
    calkit.dvc.zip.write_zip_path_map({"zipped": "zips/zipped.zip"})
    git("add", "zipped")
    assert problems()["zipped"]["kind"] == "zipped"
    # Large files in Git, but not those in Git LFS
    for path in ["big.txt", "big.bin"]:
        with open(path, "w") as f:
            f.write("x" * 2048)
    with open(".gitattributes", "w") as f:
        f.write("*.bin filter=lfs\n")
    git("add", "big.txt", "big.bin", ".gitattributes")
    large = [
        p["path"]
        for p in calkit.dvc.get_storage_problems(large_mb=0.001)
        if p["kind"] == "large"
    ]
    assert "big.txt" in large
    assert "big.bin" not in large


def test_get_git_output_paths(tmp_dir: str) -> None:
    def get_paths(dvc_repo: dvc.repo.Repo | None = None) -> dict[str, str]:
        base = Path(".").resolve()
        return {
            Path(path).relative_to(base).as_posix(): name
            for path, name in calkit.dvc.get_git_output_paths(
                dvc_repo=dvc_repo
            ).items()
        }

    subprocess.check_call(["calkit", "init"])
    with open("README.md", "w") as f:
        f.write(
            "```sh calkit stage name=plot "
            "outputs=[{path: figures, storage: git}, other.png]\n"
            "echo\n"
            "```\n"
        )
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"] = {
        "stages": {
            "make": {
                "kind": "shell-command",
                "environment": "_system",
                "command": "echo",
                "outputs": [
                    {"path": "results", "storage": "git"},
                    "data",
                    {"path": "scratch", "storage": None},
                ],
            },
            # Blocks of Markdown are stages of their own
            "README.md": {"kind": "markdown", "target_path": "README.md"},
            # Only an iterated stage's outputs stored in Git, though another's
            # path would match its template
            "it": {
                "kind": "shell-command",
                "environment": "_system",
                "command": "echo {v}",
                "iterate_over": [{"arg_name": "v", "values": ["a", "b"]}],
                "outputs": [
                    {"path": "data/{v}.csv", "storage": "git"},
                    {"path": "data/{v}.full.csv", "storage": None},
                ],
            },
            # As is each diff of a LaTeX document
            "paper": {
                "kind": "latex",
                "environment": "_system",
                "target_path": "paper/paper.tex",
                "pdf_storage": "git",
                "diffs": ["v1"],
                "diff_pdf_storage": "git",
            },
        }
    }
    # An inline subproject's stages are run from here, but not an isolated
    # one's, which has its own DVC repo
    for sp, isolated in [("sub", False), ("iso", True)]:
        os.makedirs(
            os.path.join(sp, ".dvc" if isolated else ""), exist_ok=True
        )
        with open(os.path.join(sp, "calkit.yaml"), "w") as f:
            calkit.ryaml.dump(
                {
                    "pipeline": {
                        "stages": {
                            "c": {
                                "kind": "shell-command",
                                "environment": "_system",
                                "command": "echo",
                                "outputs": [{"path": "out", "storage": "git"}],
                            }
                        }
                    }
                },
                f,
            )
    ck_info["subprojects"] = [{"path": "sub"}, {"path": "iso"}]
    calkit.save_calkit_info(ck_info)
    diff_path = calkit.latex.get_diff_path("paper/paper.tex", "v1", "HEAD")
    expected = {
        "results": "make",
        "figures": "README.md/plot",
        "paper/paper.pdf": "paper",
        diff_path: calkit.latex.get_diff_stage_name("paper", "v1", "HEAD"),
        "sub/out": "sub/dvc.yaml:c",
    }
    # An iterated stage's are found in DVC's index, once compiled
    assert get_paths() == expected
    calkit.pipeline.to_dvc(write=True)
    dvc_repo = calkit.dvc.get_dvc_repo()
    try:
        assert get_paths(dvc_repo) == expected | {
            "data/a.csv": "it@a",
            "data/b.csv": "it@b",
        }
    finally:
        dvc_repo.close()


def test_get_unstored_output_files(tmp_dir: str) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], text=True)

    def get_unstored(
        stages: list[str] | None = None, tracked: bool = False
    ) -> dict:
        dvc_repo = calkit.dvc.get_dvc_repo()
        try:
            return {
                u["path"]: u
                for u in calkit.dvc.get_unstored_output_files(
                    dvc_repo=dvc_repo, stages=stages, tracked=tracked
                )
            }
        finally:
            dvc_repo.close()

    def get_problems() -> dict:
        return {
            p["path"]: p
            for p in calkit.dvc.get_storage_problems(large_mb=None)
        }

    subprocess.check_call(["calkit", "init"])
    # Only the outputs are run, so nothing is staged by the run itself
    subprocess.check_call(["dvc", "config", "core.autostage", "false"])
    with open(".gitignore", "a") as f:
        f.write("*.log\n*.tmp\n/whole/\n")
    with open(".dvcignore", "a") as f:
        f.write("*.tmp\n")
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"] = {
        "stages": {
            "make": {
                "kind": "shell-command",
                "environment": "_system",
                "command": (
                    "mkdir -p logs/sub data/cache whole "
                    "&& echo a > logs/a.txt && echo l > logs/sub/run.log "
                    "&& echo s > logs/skip.tmp && echo l > single.log "
                    "&& echo d > data/d.csv && echo t > data/t.tmp "
                    "&& echo w > whole/w.txt && echo s > scratch.log"
                ),
                "outputs": [
                    {"path": "logs", "storage": "git"},
                    {"path": "single.log", "storage": "git"},
                    {"path": "whole", "storage": "git"},
                    # Untracked on purpose
                    {"path": "scratch.log", "storage": None},
                    "data",
                ],
            },
            "other": {
                "kind": "shell-command",
                "environment": "_system",
                "command": "mkdir -p other && echo o > other/o.log",
                "outputs": [{"path": "other", "storage": "git"}],
            },
        }
    }
    calkit.save_calkit_info(ck_info)
    subprocess.check_call(["calkit", "run"])
    # Running un-ignores outputs stored in Git, so ignore them again
    with open(".gitignore", "a") as f:
        f.write("/single.log\n/whole/\n")
    # Neither stores what Git ignores in an output stored in Git, unless
    # .dvcignore excludes it too
    unstored = get_unstored()
    assert set(unstored) == {"logs", "single.log", "whole", "other"}
    assert unstored["logs"] == {
        "path": "logs",
        "stage": "make",
        "files": ["logs/sub/run.log"],
        "rules": ["'*.log' in .gitignore"],
    }
    assert unstored["single.log"]["files"] == ["single.log"]
    assert unstored["whole"]["rules"] == ["'/whole/' in .gitignore"]
    # Only for the stages asked about
    assert set(get_unstored(stages=["other"])) == {"other"}
    # As storage problems, an output ignored as a whole is that rather than
    # files in it
    problems = get_problems()
    assert problems["whole"]["kind"] == "ignored"
    assert problems["single.log"]["kind"] == "ignored"
    assert problems["logs"]["kind"] == "ignored-files"
    assert problems["logs"]["store_in"] == "git"
    assert problems["logs"]["files"] == ["logs/sub/run.log"]
    assert problems["logs"]["message"] == (
        "logs is stored in Git, but Git ignores 1 file in it: "
        "logs/sub/run.log ('*.log' in .gitignore)"
    )
    assert "data" not in problems
    # Once in Git, they're stored, though one that both leave out shouldn't
    # be
    git("add", "-f", "logs", "single.log", "whole", "other")
    assert get_unstored() == {}
    (problem,) = get_problems().values()
    assert problem["kind"] == "excluded-tracked"
    assert problem["files"] == ["logs/skip.tmp"]
    assert get_unstored(tracked=True)["logs"]["files"] == ["logs/skip.tmp"]
    git("rm", "-q", "--cached", "logs/skip.tmp")
    assert get_problems() == {}
    # A file DVC leaves out of a directory it caches, but Git tracks anyway,
    # isn't tracked by both, though the rest of the directory can be
    git("add", "-f", "data/t.tmp")
    assert get_problems() == {}
    git("add", "-f", "data/d.csv")
    problem = get_problems()["data"]
    assert problem["kind"] == "both"
    assert problem["files"] == ["data/d.csv"]


def test_stage_git_outputs(tmp_dir: str) -> None:
    repo = git.Repo.init()
    os.makedirs("out")
    for fname in ["a.txt", "gone.txt"]:
        with open(os.path.join("out", fname), "w") as f:
            f.write(fname)
    repo.git.add("out")
    repo.git.commit("-qm", "Add")
    os.remove(os.path.join("out", "gone.txt"))
    with open(os.path.join("out", "new.txt"), "w") as f:
        f.write("new")
    with open(os.path.join("out", "big.bin"), "wb") as f:
        f.truncate((calkit.dvc.LARGE_MB + 1) * 1024**2)
    # Deletions and new files are staged, but not one too large for Git
    assert calkit.dvc.stage_git_outputs(repo, ["out"]) == ["out/big.bin"]
    assert repo.git.diff("--cached", "--name-status").split() == [
        "D",
        "out/gone.txt",
        "A",
        "out/new.txt",
    ]
    # A notebook goes into Git as DVC hashes it, not as a clean filter like
    # nbstripout would leave it, whether added or force-added
    repo.git.config("filter.strip.clean", "sed s/output//")
    with open(".gitattributes", "w") as f:
        f.write("*.ipynb filter=strip\n")
    with open(".gitignore", "w") as f:
        f.write("ignored/\n")
    for dname in ["out", "ignored"]:
        os.makedirs(dname, exist_ok=True)
        with open(os.path.join(dname, "n.ipynb"), "w") as f:
            f.write("output\n")
    calkit.dvc.stage_git_outputs(repo, ["out"])
    calkit.dvc.force_add_ignored_files(repo, ["ignored/n.ipynb"])
    # Paths are only themselves, not patterns
    for fname in ["d[1].csv", "d1.csv"]:
        with open(os.path.join("ignored", fname), "w") as f:
            f.write("d")
    calkit.dvc.force_add_ignored_files(repo, ["ignored/d[1].csv"])
    assert repo.git.ls_files("ignored").split() == [
        "ignored/d[1].csv",
        "ignored/n.ipynb",
    ]
    for dname in ["out", "ignored"]:
        assert repo.git.show(f":{dname}/n.ipynb") == "output"


def test_autostage_enabled(tmp_dir: str) -> None:
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(
        ["calkit", "dvc", "remote", "add", "-f", "calkit", "ck://a/b"]
    )
    assert calkit.dvc.autostage_enabled()
    # Read before anything else opens the repo, which then accepts the 'ck'
    # remote, in a process of its own, since what's registered is global
    subprocess.check_call(
        [
            sys.executable,
            "-c",
            "import calkit.dvc as d; d.autostage_enabled(); d.get_dvc_repo()",
        ]
    )


def test_split_lock_stage_name():
    assert calkit.dvc.split_lock_stage_name("a") == (None, "a")
    assert calkit.dvc.split_lock_stage_name("sub/dvc.yaml:a") == ("sub", "a")
    assert calkit.dvc.split_lock_stage_name("a/b/dvc.yaml:c") == ("a/b", "c")
    # As DVC names a subproject's stage on Windows
    assert calkit.dvc.split_lock_stage_name("sub\\dvc.yaml:a") == ("sub", "a")
    # A colon that isn't after a dvc.yaml is part of the name
    assert calkit.dvc.split_lock_stage_name("a:b") == (None, "a:b")


def test_ensure_writable_site_cache(tmp_path, monkeypatch):
    import dvc.dirs

    if sys.platform == "win32":
        pytest.skip("relies on POSIX permissions")
    if os.geteuid() == 0:
        pytest.skip("root can write anywhere")
    shared = tmp_path / "var-tmp" / "dvc"
    fallback = str(tmp_path / "cache" / "dvc" / "site")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("DVC_SITE_CACHE_DIR", raising=False)
    monkeypatch.setattr(
        dvc.dirs,
        "site_cache_dir",
        lambda config=None: os.getenv("DVC_SITE_CACHE_DIR") or str(shared),
    )
    # Missing under a writable parent, so DVC can create it
    calkit.dvc.ensure_writable_site_cache()
    assert "DVC_SITE_CACHE_DIR" not in os.environ
    # Another user's, which we can't write to
    (shared / "repo").mkdir(parents=True)
    (shared / "repo").chmod(0o555)
    try:
        calkit.dvc.ensure_writable_site_cache()
        assert os.environ["DVC_SITE_CACHE_DIR"] == fallback
        # DVC then opens repos with the fallback
        monkeypatch.chdir(tmp_path)
        subprocess.check_call(["git", "init", "-q", "proj"])
        subprocess.check_call(["dvc", "init", "-q"], cwd="proj")
        monkeypatch.delenv("DVC_SITE_CACHE_DIR")
        repo = calkit.dvc.get_dvc_repo("proj")
        assert repo.site_cache_dir.startswith(fallback)
        repo.close()
        # One the user set is left alone
        monkeypatch.setenv("DVC_SITE_CACHE_DIR", "/somewhere")
        calkit.dvc.ensure_writable_site_cache()
        assert os.environ["DVC_SITE_CACHE_DIR"] == "/somewhere"
    finally:
        (shared / "repo").chmod(0o755)


def test_get_stage_output_dvc_files(tmp_dir):
    for path in ["fig.png.dvc", "sub/plot.png.dvc", "results.dvc"]:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write("outs:\n- path: x\n")
    stages = {
        "plot": {"cmd": "x", "outs": ["fig.png", {"other.png": {}}]},
        "nested": {"cmd": "x", "wdir": "sub", "outs": [{"plot.png": {}}]},
        "folder": {"cmd": "x", "outs": ["results/"]},
        "iterated": {"cmd": "x", "outs": ["${item}.png"]},
    }
    # Paths a stage makes with a .dvc file of their own, wherever it runs
    assert calkit.dvc.get_stage_output_dvc_files(stages) == [
        {"path": "fig.png", "dvc_file": "fig.png.dvc", "stage": "plot"},
        {
            "path": "sub/plot.png",
            "dvc_file": "sub/plot.png.dvc",
            "stage": "nested",
        },
        {"path": "results", "dvc_file": "results.dvc", "stage": "folder"},
    ]
    # Reported on their own by the storage check, since DVC can't index the
    # project with them
    subprocess.check_call(["git", "init", "-q"])
    with open("dvc.yaml", "w") as f:
        f.write("stages:\n  plot:\n    cmd: x\n    outs:\n    - fig.png\n")
    [problem] = calkit.dvc.get_storage_problems(large_mb=None, ck_info={})
    assert problem["kind"] == "stage-output-dvc-file"
    assert problem["dvc_file"] == "fig.png.dvc"
    assert problem["stage"] == "plot"


def test_untrack_cached_stage_outputs(tmp_dir):
    subprocess.check_call(["git", "init", "-q"])
    os.makedirs("figs")
    for path in ["fig.png", "kept.png", "figs/a.png", "other.txt"]:
        with open(path, "w") as f:
            f.write("x")
    subprocess.check_call(["git", "add", "-A"])
    stages = {
        "plot": {
            "cmd": "x",
            "outs": ["fig.png", {"kept.png": {"cache": False}}],
        },
        "folder": {"cmd": "x", "outs": ["figs/"]},
    }
    # Only what DVC caches, a file or a folder, and not what's kept in Git
    found = calkit.dvc.untrack_cached_stage_outputs(stages)
    assert found == [
        {"path": "fig.png", "stage": "plot"},
        {"path": "figs", "stage": "folder"},
    ]
    tracked = subprocess.check_output(["git", "ls-files"], text=True).split()
    assert tracked == ["kept.png", "other.txt"]
    assert os.path.isfile("fig.png") and os.path.isfile("figs/a.png")
    assert calkit.dvc.untrack_cached_stage_outputs(stages) == []


def test_running_processes_in_project_below_dvc_root(tmp_dir):
    import json
    import time

    from calkit.dvc.core import _rwlock_holder_is_live

    with open("holder.py", "w") as f:
        f.write("import time\ntime.sleep(120)\n")
    argv = [sys.executable, "holder.py"]
    proc = subprocess.Popen(argv)
    cmd = " ".join(argv)
    try:
        deadline = time.monotonic() + 10
        while not _rwlock_holder_is_live(proc.pid, cmd):
            assert time.monotonic() < deadline, "Lock holder never started"
            time.sleep(0.05)
        os.makedirs(os.path.join(".dvc", "tmp"))
        os.makedirs(os.path.join("projects", "a"))
        os.makedirs(os.path.join("projects", "b"))
        out = os.path.abspath(os.path.join("projects", "a", "out.txt"))
        with open(os.path.join(".dvc", "tmp", "rwlock"), "w") as f:
            json.dump({"write": {out: {"pid": proc.pid, "cmd": cmd}}}, f)
        holders = calkit.dvc.get_running_pipeline_processes("projects/a")
        assert [h["pid"] for h in holders] == [proc.pid]
        assert calkit.dvc.get_running_pipeline_processes("projects/b") == []
        assert calkit.dvc.get_running_pipeline_processes() == [
            {"pid": proc.pid, "cmd": cmd}
        ]
    finally:
        proc.terminate()
        proc.wait()


def test_implied_remotes(tmp_dir: str) -> None:
    def write(path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def init(path: str) -> None:
        subprocess.check_call(["dvc", "init", "-q", "--subdir"], cwd=path)

    subprocess.check_call(["git", "init", "-q"])
    write(
        "calkit.yaml",
        "owner: o\nname: top\nsubprojects:\n  - path: subs/isolated\n",
    )
    write("subs/isolated/calkit.yaml", "name: isolated\n")
    write("examples/a/calkit.yaml", "owner: o\nname: a\nhub: calkit.io\n")
    write("examples/b/calkit.yaml", "owner: o\nname: b\n")
    subprocess.check_call(["dvc", "init", "-q"])
    for path in ["subs/isolated", "examples/a", "examples/b"]:
        init(path)
    # Only a project naming a hub implies a remote, its own, and never the
    # one of the project whose repo it's in
    subprocess.check_call(
        ["dvc", "remote", "add", "-q", "-d", "mine", "s3://bucket/path"]
    )
    assert calkit.dvc.get_remotes() == {"mine": "s3://bucket/path"}
    assert calkit.dvc.get_remotes("examples/a") == {"calkit": "ck://o/a"}
    assert calkit.dvc.get_remotes("examples/b") == {}
    assert calkit.dvc.get_remotes("examples/a", include_implied=False) == {}
    config = calkit.dvc.get_dvc_repo("examples/a").config
    assert config["core"]["remote"] == "calkit"
    with open("examples/a/.dvc/config") as f:
        assert "ck://" not in f.read()
    # A subproject shares its superproject's
    assert calkit.dvc.get_remotes("subs/isolated") == {
        "mine": "s3://bucket/path"
    }
    config = calkit.dvc.get_dvc_repo("subs/isolated").config
    assert config["core"]["remote"] == "mine"
    # Including one it implies
    subprocess.check_call(["dvc", "remote", "remove", "-q", "mine"])
    write(
        "calkit.yaml",
        "owner: o\nname: top\nhub: calkit.io\n"
        "subprojects:\n  - path: subs/isolated\n",
    )
    assert calkit.dvc.get_remotes("subs/isolated") == {"calkit": "ck://o/top"}
    # One added for imports is only for reading another project's data
    subprocess.check_call(
        ["dvc", "remote", "add", "-q", "x:y", "s3://other"], cwd="examples/a"
    )
    config = calkit.dvc.get_dvc_repo("examples/a").config
    assert config["core"]["remote"] == "calkit"
    assert set(config["remote"]) == {"calkit", "x:y"}
    subprocess.check_call(
        ["dvc", "remote", "remove", "-q", "x:y"], cwd="examples/a"
    )
    # Its own name is needed, since the Git remote names the project at the
    # top of the repo
    subprocess.check_call(
        ["git", "remote", "add", "origin", "https://github.com/o/top"]
    )
    write("examples/b/calkit.yaml", "hub: calkit.io\n")
    assert calkit.dvc.get_remotes("examples/b") == {}
    # A neighbor's subproject has the neighbor's, not that of the DVC repo
    # the neighbor is below
    write(
        "examples/c/calkit.yaml",
        "owner: o\nname: c\nhub: calkit.io\nsubprojects:\n  - path: sub\n",
    )
    write("examples/c/sub/calkit.yaml", "name: sub\n")
    init("examples/c/sub")
    assert calkit.dvc.get_remotes("examples/c/sub") == {"calkit": "ck://o/c"}
    # An HTTP remote a subproject shares isn't in its own config
    assert calkit.dvc.get_remotes("subs/isolated", include_implied=False) == {}
    # A configured remote wins
    subprocess.check_call(
        ["dvc", "remote", "add", "-q", "-d", "own", "s3://own/path"],
        cwd="examples/a",
    )
    assert calkit.dvc.get_remotes("examples/a") == {"own": "s3://own/path"}
    subprocess.check_call(
        ["dvc", "remote", "remove", "-q", "own"], cwd="examples/a"
    )
    # As does keeping data on this machine
    write(os.path.join("examples/a", calkit.dvc.DECLINED_STORAGE_PATH), "")
    assert calkit.dvc.get_remotes("examples/a") == {}


def test_find_project_needing_repo(tmp_dir: str) -> None:
    def write(path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["dvc", "init", "-q"])
    write("examples/a/calkit.yaml", "name: a\n")
    # The folder above isn't a project
    assert calkit.dvc.find_project_needing_repo("examples/a") is None
    write("calkit.yaml", "name: top\nsubprojects:\n  - path: sub\n")
    write("sub/calkit.yaml", "name: sub\n")
    assert calkit.dvc.find_project_needing_repo(
        "examples/a"
    ) == os.path.realpath("examples/a")
    assert calkit.dvc.find_project_needing_repo("sub") is None
    assert calkit.dvc.find_project_needing_repo(".") is None
    # Wherever in the project it's asked
    os.makedirs("examples/a/scripts")
    for path in ["examples/a/scripts", "examples/a/sub"]:
        os.makedirs(path, exist_ok=True)
        found = calkit.dvc.find_project_needing_repo(path)
        assert found == os.path.realpath("examples/a")
    write("examples/a/calkit.yaml", "name: a\nsubprojects: [{path: sub}]\n")
    write("examples/a/sub/calkit.yaml", "name: sub\n")
    found = calkit.dvc.find_project_needing_repo("examples/a/sub")
    assert found == os.path.realpath("examples/a")
    # One that already uses the repo keeps using it
    write("examples/a/data/raw.csv.dvc", "outs: []\n")
    assert calkit.dvc.find_project_needing_repo("examples/a") is None
    os.remove("examples/a/data/raw.csv.dvc")
    write("examples/a/dvc.lock", "schema: '2.0'\n")
    assert calkit.dvc.find_project_needing_repo("examples/a") is None
    os.remove("examples/a/dvc.lock")
    subprocess.check_call(["dvc", "init", "-q", "--subdir"], cwd="examples/a")
    assert calkit.dvc.find_project_needing_repo("examples/a") is None


def test_repo_imports(tmp_dir, monkeypatch):
    import atexit

    import dvc.repo.open_repo
    import dvc.scm

    from calkit.dvc import (
        get_repo_import_paths,
        import_from_repo,
        out_modified,
        read_repo_import,
        run_dvc_command,
        tracks_path,
    )

    actor = git.Actor("Tester", "t@example.com")

    def commit(repo, message):
        repo.git.add("-A")
        repo.index.commit(message, author=actor, committer=actor)
        return repo.head.commit.hexsha

    def write(path, text):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        # Sizes are checked, so no line ending is converted
        with open(path, "w", newline="\n") as f:
            f.write(text)

    # A repo that keeps one file in DVC, with a remote, and one in Git
    src = os.path.abspath("src")
    remote = os.path.abspath("remote")
    os.makedirs(remote)
    src_repo = git.Repo.init(src, initial_branch="main")
    assert run_dvc_command(["init", "-q"], cwd=src) == 0
    run_dvc_command(["remote", "add", "-q", "-d", "local", remote], cwd=src)
    write(os.path.join(src, "data", "big.csv"), "a\n1\n")
    write(os.path.join(src, "data", "small.csv"), "b\n2\n")
    assert run_dvc_command(["add", "-q", "data/big.csv"], cwd=src) == 0
    first_rev = commit(src_repo, "init")
    assert run_dvc_command(["push", "-q"], cwd=src) == 0
    assert tracks_path("data/big.csv", repo_dir=src)
    # A folder with anything in DVC counts, since Git has only part of it
    assert tracks_path("data", repo_dir=src)
    assert not tracks_path("data/small.csv", repo_dir=src)
    assert not tracks_path("data/missing.csv", repo_dir=src)
    os.makedirs("project")
    monkeypatch.chdir("project")
    # A project with no DVC repo has nothing to track an import with
    repo = git.Repo.init(".", initial_branch="main")
    with pytest.raises(ValueError, match="calkit init"):
        import_from_repo(src, "data/big.csv", "in/big.csv")
    assert run_dvc_command(["init", "-q"]) == 0
    assert read_repo_import("in/big.csv") is None
    assert get_repo_import_paths() == []
    imported = import_from_repo(src, "data/big.csv", "in/big.csv")
    assert imported == read_repo_import("in/big.csv")
    assert imported["url"] == src
    assert imported["path"] == "data/big.csv"
    assert imported["rev"] is None
    assert imported["rev_lock"] == first_rev
    assert imported["size"] == 4
    with open("in/big.csv") as f:
        assert f.read() == "a\n1\n"
    assert "in/big.csv" in repo.ignored("in/big.csv")
    # Found whether or not Git has its .dvc file yet, unlike one DVC
    # tracks without having imported it
    write("own.csv", "c\n3\n")
    assert run_dvc_command(["add", "-q", "own.csv"]) == 0
    assert read_repo_import("own.csv") is None
    assert get_repo_import_paths() == ["in/big.csv"]
    commit(repo, "import")
    assert get_repo_import_paths() == ["in/big.csv"]
    # An edit is seen, by DVC's own record of what it imported
    assert not out_modified("in/big.csv")
    write("in/big.csv", "edited\n")
    assert out_modified("in/big.csv")
    assert not out_modified("in/missing.csv")
    # The source changes on a branch, and the import is moved to follow it,
    # then back to the default branch, which takes importing again
    src_repo.git.checkout("-b", "next")
    write(os.path.join(src, "data", "big.csv"), "a\n2\n")
    assert run_dvc_command(["add", "-q", "data/big.csv"], cwd=src) == 0
    next_rev = commit(src_repo, "change")
    assert run_dvc_command(["push", "-q"], cwd=src) == 0
    src_repo.git.checkout("main")
    assert run_dvc_command(["checkout", "-q"], cwd=src) == 0
    imported = import_from_repo(src, "data/big.csv", "in/big.csv", rev="next")
    assert (imported["rev"], imported["rev_lock"]) == ("next", next_rev)
    with open("in/big.csv") as f:
        assert f.read() == "a\n2\n"
    imported = import_from_repo(src, "data/big.csv", "in/big.csv")
    assert (imported["rev"], imported["rev_lock"]) == (None, first_rev)
    with open("in/big.csv") as f:
        assert f.read() == "a\n1\n"
    with pytest.raises(ValueError, match="Failed to import data/none.csv"):
        import_from_repo(src, "data/none.csv", "in/none.csv")
    # DVC clones a source over the form of its URL that works here, while
    # the .dvc file keeps the one it was given
    asked = []

    def get_reachable_url(url, wdir=None):
        asked.append(url)
        # As a path, since DVC can't fetch from a file URL on Windows
        return src

    monkeypatch.setattr(calkit.git, "get_reachable_url", get_reachable_url)
    url = "https://github.com/calkit-test/repo-imports.git"
    imported = import_from_repo(url, "data/big.csv", "in/remote.csv")
    assert asked == [url]
    assert imported["url"] == url
    assert imported["rev_lock"] == first_rev
    with open("in/remote.csv") as f:
        assert f.read() == "a\n1\n"
    # One that can't be read either way is cloned as it's written
    monkeypatch.setattr(calkit.git, "get_reachable_url", lambda url: None)
    cloned = []

    def clone(url, to_path, **kwargs):
        cloned.append(url)
        raise RuntimeError("Not cloned")

    monkeypatch.setattr(dvc.scm.Git, "clone", clone)
    # Its clones are removed when the process exits, which DVC only does
    # when run as a command
    registered = []
    register = atexit.register
    monkeypatch.setattr(
        atexit, "register", lambda f: registered.append(f) or register(f)
    )
    with pytest.raises(RuntimeError, match="Not cloned"):
        dvc.scm.clone("https://github.com/calkit-test/other.git", "other")
    assert cloned == ["https://github.com/calkit-test/other.git"]
    assert registered == [dvc.repo.open_repo.clean_repos]
    assert os.path.isdir(dvc.repo.open_repo.CLONES[url][0])

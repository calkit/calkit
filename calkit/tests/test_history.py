"""Tests for ``calkit.history``."""

import hashlib
import os
import stat
import subprocess

import pytest
import yaml

import calkit.history
from calkit.history import (
    get_restore_plan,
    get_sources,
    get_versions,
    read_version,
    restore,
)


def test_restore(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=T", "-c", "user.email=t@example.com"]
            + list(args),
            text=True,
        ).strip()

    def get_md5(content: bytes) -> str:
        return hashlib.md5(content).hexdigest()

    def save(message: str, script: str, deck: bytes, figure: bytes) -> str:
        # As a run leaves it: the figure in DVC's cache, recorded as its
        # stage's output, with the deck it's exported from in DVC too
        with open("plot.py", "w") as f:
            f.write(script)
        with open("deck.pptx", "wb") as f:
            f.write(deck)
        subprocess.check_call(["dvc", "add", "-q", "deck.pptx"])
        md5 = get_md5(figure)
        cache_dir = os.path.join(".dvc", "cache", "files", "md5", md5[:2])
        os.makedirs(cache_dir, exist_ok=True)
        with open(os.path.join(cache_dir, md5[2:]), "wb") as f:
            f.write(figure)
        lock["stages"]["plot"] = {
            "cmd": "python plot.py",
            "deps": [
                {"path": ".calkit/env-locks/py.json", "md5": "e1"},
                {"path": ".calkit/notebooks/cleaned/fit.ipynb", "md5": "n1"},
                {"path": "deck.pptx", "md5": get_md5(deck)},
                {"path": "plot.py", "md5": get_md5(script.encode())},
                {"path": "uv.lock", "md5": "u1"},
            ],
            "outs": [{"path": "fig.png", "md5": md5}],
        }
        with open("dvc.lock", "w") as f:
            yaml.safe_dump(lock, f)
        git("add", "-A")
        git("commit", "-q", "-m", message)
        return git("rev-parse", "HEAD")

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    subprocess.check_call(["dvc", "init", "-q"])
    with open(".gitignore", "w") as f:
        f.write("/fig.png\n")
    with open("fit.ipynb", "w") as f:
        f.write("{}")
    lock: dict = {"schema": "2.0", "stages": {}}
    first = save("Run pipeline", "print(1)\n", b"deck 1", b"figure 1")
    # A commit that changes another stage's record isn't a version
    lock["stages"]["other"] = {
        "cmd": "true",
        "outs": [{"path": "x", "md5": "a"}],
    }
    second = save("Add a stage", "print(1)\n", b"deck 1", b"figure 1")
    third = save("Edit the deck", "print(2)\n", b"deck 2", b"figure 2")
    # Versions are the commits at which each changed, however it's kept
    versions = get_versions("fig.png")
    assert [(v["git_rev"], v["storage"]) for v in versions] == [
        (third, "dvc-lock"),
        (first, "dvc-lock"),
    ]
    assert versions[0]["message"] == "Edit the deck"
    assert [v["git_rev"] for v in get_versions("plot.py")] == [third, first]
    assert [v["storage"] for v in get_versions("deck.pptx")] == [
        "dvc-pointer",
        "dvc-pointer",
    ]
    assert get_versions("nope.txt") == []
    # Old content comes from Git or DVC's cache
    assert read_version("fig.png", first) == b"figure 1"
    assert read_version("plot.py", second) == b"print(1)\n"
    assert read_version("deck.pptx", first) == b"deck 1"
    os.remove(calkit.history.get_cache_path(get_md5(b"figure 2"), "."))
    with pytest.raises(FileNotFoundError):
        read_version("fig.png", third)
    # It was made from what its stage read that no stage makes, apart from
    # environments, with a notebook rather than its cleaned copy
    assert get_sources("fig.png", first) == {
        "stage": "plot",
        "cmd": "python plot.py",
        "paths": ["deck.pptx", "fit.ipynb", "plot.py"],
    }
    assert get_sources("plot.py", first)["paths"] == ["plot.py"]
    plan = get_restore_plan("fig.png", first)
    assert plan["paths"] == ["deck.pptx", "plot.py"]
    assert not plan["unsaved"] and not plan["reason"]
    assert not plan["command_changed"]
    assert get_restore_plan("fig.png", third)["reason"] == (
        "Nothing it was made from has changed since"
    )
    # Unsaved changes aren't overwritten, in Git or in a file DVC keeps
    with open("plot.py", "w") as f:
        f.write("print(3)\n")
    assert get_restore_plan("fig.png", first)["unsaved"] == ["plot.py"]
    with pytest.raises(ValueError, match="Unsaved changes to plot.py"):
        restore("fig.png", first)
    git("checkout", "--", "plot.py")
    with open("deck.pptx", "wb") as deck_file:
        deck_file.write(b"deck 3")
    assert get_restore_plan("fig.png", first)["unsaved"] == ["deck.pptx"]
    with open("deck.pptx", "wb") as deck_file:
        deck_file.write(b"deck 2")
    # Restoring puts back what it was made from, and nothing else
    assert restore("fig.png", first) == ["deck.pptx", "plot.py"]
    with open("plot.py") as f:
        assert f.read() == "print(1)\n"
    with open("deck.pptx", "rb") as f:
        assert f.read() == b"deck 1"
    assert git("rev-parse", "HEAD") == third
    assert "other" in yaml.safe_load(open("dvc.lock"))["stages"]
    # A version of a deck that's in no cache leaves everything as it was
    git("reset", "-q", "--hard")
    subprocess.check_call(["dvc", "checkout", "-q"])
    cache_path = calkit.history.get_cache_path(get_md5(b"deck 1"), ".")
    # DVC keeps what's in its cache read-only, which stops Windows removing it
    os.chmod(cache_path, stat.S_IWRITE)
    os.remove(cache_path)
    with pytest.raises(ValueError, match="isn't on this machine"):
        restore("fig.png", first)
    with open("deck.pptx", "rb") as f:
        assert f.read() == b"deck 2"
    assert git("status", "--porcelain") == ""
    # One no stage made then, which a stage makes now, can't go back
    with open("drawn.png", "w") as f:
        f.write("by hand")
    git("add", "-f", "drawn.png")
    git("commit", "-q", "-m", "Draw by hand")
    by_hand = git("rev-parse", "HEAD")
    git("rm", "-q", "--cached", "drawn.png")
    lock["stages"]["draw"] = {
        "cmd": "draw",
        "outs": [{"path": "drawn.png", "md5": "d2"}],
    }
    save("Draw with a stage", "print(2)\n", b"deck 2", b"figure 2")
    assert get_restore_plan("drawn.png", by_hand)["reason"] == (
        "No stage made it then; draw does now"
    )

"""Tests for the pipeline's usage numbers script."""

from __future__ import annotations

import csv
import importlib.util
import json
import os
import subprocess
import types

import git
import pytest
from pytest_test_utils import TmpDir

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))


@pytest.fixture(scope="module")
def traction() -> types.ModuleType:
    # A script, not part of the package, so it can't simply be imported
    fpath = os.path.join(REPO_ROOT, "scripts", "traction.py")
    spec = importlib.util.spec_from_file_location("traction", fpath)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_update_history(
    traction: types.ModuleType,
    tmp_dir: TmpDir,
    tmp_path_factory: pytest.TempPathFactory,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def commit_snapshot(snapshot: dict | str) -> None:
        text = snapshot if isinstance(snapshot, str) else json.dumps(snapshot)
        (tmp_dir / "results.json").write_text(text)
        repo.index.add(["results.json"])
        repo.index.commit("Update")

    def get_rows() -> list[dict]:
        with open("history.csv", newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def update(
        snapshot: dict | None = None, carry_refs: list[str] | None = None
    ) -> str:
        traction.update_history(
            "history.csv", "results.json", snapshot, carry_refs=carry_refs
        )
        return str(capsys.readouterr().out)

    repo = git.Repo.init(tmp_dir)
    # Two commits on one day, of which the last wins, a day with a column
    # the first lacks and a list and a mapping to leave out, versions
    # without a day, and a commit that deletes the file
    commit_snapshot({"date": "2026-01-01", "users": 1})
    commit_snapshot({"date": "2026-01-01", "users": 2})
    commit_snapshot("not JSON")
    commit_snapshot({"users": 9})
    commit_snapshot({"date": None, "users": 9})
    commit_snapshot({"date": "2026-01-02", "users": 3, "stars": None})
    repo.index.remove(["results.json"], working_tree=True)
    repo.index.commit("Delete")
    commit_snapshot(
        {
            "date": "2026-01-04",
            "users": 5,
            "stars": 7,
            "excluded": ["a"],
            "by_kind": {"a": 1},
        }
    )
    # No table yet, so every day comes from Git, in the latest day's columns
    assert update() == ""
    with open("history.csv", encoding="utf-8") as f:
        assert f.read() == (
            "date,users,stars\n2026-01-01,2,\n2026-01-02,3,\n2026-01-04,5,7\n"
        )
    # A complete table doesn't change, nor does one that's run again
    complete = (tmp_dir / "history.csv").read_bytes()
    update()
    update()
    assert (tmp_dir / "history.csv").read_bytes() == complete
    # A table with a gap gets it filled, and keeps the rows and columns it
    # has, even where Git has other values or none for that day
    (tmp_dir / "history.csv").write_text(
        "date,stars,users\n2025-12-31,0,0\n2026-01-01,0,100\n2026-01-04,7,5\n"
    )
    update()
    assert get_rows() == [
        {"date": "2025-12-31", "stars": "0", "users": "0"},
        {"date": "2026-01-01", "stars": "0", "users": "100"},
        {"date": "2026-01-02", "stars": "", "users": "3"},
        {"date": "2026-01-04", "stars": "7", "users": "5"},
    ]
    # An empty table is one with every day missing
    (tmp_dir / "history.csv").write_text("")
    update()
    assert (tmp_dir / "history.csv").read_bytes() == complete
    # A snapshot replaces its day's row, or adds one, with new columns last
    update({"date": "2026-01-04", "users": 6, "stars": 8, "excluded": ["a"]})
    update({"date": "2026-01-05", "users": 7, "forks": 1})
    assert get_rows()[2:] == [
        {"date": "2026-01-04", "users": "6", "stars": "8", "forks": ""},
        {"date": "2026-01-05", "users": "7", "stars": "", "forks": "1"},
    ]
    # Days in the table on another ref are carried over, e.g., from a branch
    # that wasn't merged, without replacing rows the table has, and a ref
    # that doesn't exist, or has no table, carries nothing
    update()
    kept = (tmp_dir / "history.csv").read_bytes()
    repo.git.checkout("-b", "unmerged")
    (tmp_dir / "history.csv").write_text(
        "date,users\n2026-01-03,4\n2026-01-04,50\n"
    )
    repo.index.add(["history.csv"])
    repo.index.commit("Add table")
    repo.git.checkout("-")
    (tmp_dir / "history.csv").write_bytes(kept)
    assert update(carry_refs=["missing", "HEAD", "unmerged"]) == ""
    assert [(row["date"], row["users"]) for row in get_rows()] == [
        ("2026-01-01", "2"),
        ("2026-01-02", "3"),
        ("2026-01-03", "4"),
        ("2026-01-04", "6"),
        ("2026-01-05", "7"),
    ]
    # A shallow clone warns once, and the table only gains the snapshot
    subprocess.check_call(
        [
            "git",
            "clone",
            "--quiet",
            "--depth=1",
            (tmp_dir / ".git").as_uri(),
            "shallow",
        ]
    )
    os.chdir(tmp_dir / "shallow")
    (tmp_dir / "shallow" / "history.csv").write_text(
        "date,users\n2026-01-02,3\n"
    )
    out = update({"date": "2026-01-05", "users": 7})
    assert out.count("\n") == 1 and out.startswith("Warning: ")
    assert get_rows() == [
        {"date": "2026-01-02", "users": "3"},
        {"date": "2026-01-05", "users": "7"},
    ]
    # So does a directory that isn't a Git repo, where a table can start too
    os.chdir(tmp_path_factory.mktemp("no-git"))
    with open("history.csv", "w", encoding="utf-8") as f:
        f.write("date,users\n2026-01-02,3\n")
    assert update().startswith("Warning: ")
    assert get_rows() == [{"date": "2026-01-02", "users": "3"}]
    os.remove("history.csv")
    assert update({"date": "2026-01-06", "users": 8}).count("\n") == 1
    assert get_rows() == [{"date": "2026-01-06", "users": "8"}]

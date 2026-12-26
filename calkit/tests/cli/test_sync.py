"""Tests for the sync CLI commands."""

import subprocess
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from calkit.cli.main import app

runner = CliRunner()


def test_sync_help():
    result = runner.invoke(app, ["sync", "--help"])
    assert result.exit_code == 0
    assert "Sync with external systems" in result.output
    assert "git" in result.output
    assert "dvc" in result.output
    assert "overleaf" in result.output
    assert "all" in result.output


def test_sync_git_calls_pull_and_push():
    mock_repo = MagicMock()
    mock_repo.remotes = ["origin"]
    with patch("calkit.git.get_repo", return_value=mock_repo):
        with patch("calkit.cli.main.core.pull") as mock_pull:
            with patch("calkit.cli.main.core.push") as mock_push:
                result = runner.invoke(app, ["sync", "git"])
                assert result.exit_code == 0
                mock_pull.assert_called_once_with(
                    no_dvc=True, no_check_auth=False
                )
                mock_push.assert_called_once_with(
                    no_dvc=True, no_check_auth=False
                )


def test_sync_git_errors_when_not_initialized():
    with patch("calkit.git.get_repo", side_effect=Exception("not a repo")):
        result = runner.invoke(app, ["sync", "git"])
        assert result.exit_code != 0
        assert "No Git repository found" in result.output


def test_sync_dvc_calls_pull_and_push():
    with patch("calkit.dvc.get_dvc_repo"):
        with patch("calkit.dvc.get_remotes", return_value={"origin": "url"}):
            with patch("calkit.cli.main.core.pull") as mock_pull:
                with patch("calkit.cli.main.core.push") as mock_push:
                    result = runner.invoke(app, ["sync", "dvc"])
                    assert result.exit_code == 0
                    mock_pull.assert_called_once_with(
                        no_git=True, no_check_auth=False
                    )
                    mock_push.assert_called_once_with(
                        no_git=True, no_check_auth=False
                    )


def test_sync_dvc_errors_when_not_initialized():
    from dvc.exceptions import NotDvcRepoError

    with patch(
        "calkit.dvc.get_dvc_repo", side_effect=NotDvcRepoError("no repo")
    ):
        result = runner.invoke(app, ["sync", "dvc"])
        assert result.exit_code != 0
        assert "No DVC repository found" in result.output
    # A repo that exists but can't be opened says why instead
    with patch(
        "calkit.dvc.get_dvc_repo", side_effect=PermissionError("site cache")
    ):
        result = runner.invoke(app, ["sync", "dvc"])
        assert result.exit_code != 0
        assert "Failed to open DVC repo: PermissionError" in result.output
        assert "No DVC repository found" not in result.output


def test_sync_all(tmp_path, monkeypatch):
    """Everything set up is synced in order, and one failure doesn't stop
    what can still be done.
    """
    # Never this repo, which these would pull and push
    monkeypatch.chdir(tmp_path)
    for args in [
        ["init", "-q", "-b", "main"],
        ["commit", "-q", "--allow-empty", "-m", "Start"],
        ["remote", "add", "origin", str(tmp_path / "missing.git")],
        ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ["branch", "-q", "--set-upstream-to=origin/main"],
    ]:
        subprocess.run(["git", *args], check=True)
    calls = []

    def record(name):
        def func(*args, targets=None, paths=None, **kwargs):
            calls.append((name, targets or paths))
            if (name, targets) == ("pull", ["dvc"]):
                raise RuntimeError("dvc is broken")

        return func

    with (
        patch("calkit.cli.main.core.pull", record("pull")),
        patch("calkit.cli.main.core.push", record("push")),
        patch("calkit.cli.overleaf.sync", record("overleaf")),
        patch("calkit.cli.sync._has_dvc_remote", return_value=True),
        patch(
            "calkit.overleaf.get_sync_info", return_value={"a": {}, "b": {}}
        ),
    ):
        # On its own, it's the same as 'sync all'
        for args in [["sync"], ["sync", "all"]]:
            calls.clear()
            result = runner.invoke(app, args)
            assert result.exit_code == 1
            assert "Failed to sync DVC: dvc is broken" in result.output
            assert calls == [
                ("pull", ["git"]),
                ("pull", ["dvc"]),
                ("overleaf", None),
                ("push", ["git"]),
                ("push", ["dvc"]),
            ]
        # Only one folder, given as a file in it, which doesn't need DVC
        calls.clear()
        result = runner.invoke(app, ["sync", "a/main.tex"])
        assert result.exit_code == 0, result.output
        assert calls == [
            ("pull", ["git"]),
            ("overleaf", ["a"]),
            ("push", ["git"]),
        ]


def test_sync_overleaf_is_accessible():
    # Since we can't easily mock the entire overleaf sync environment here
    # without duplicating test_overleaf.py, we just test that the command
    # is registered and displays its help correctly.
    result = runner.invoke(app, ["sync", "overleaf", "--help"])
    assert result.exit_code == 0
    assert "Sync folders with Overleaf" in result.output

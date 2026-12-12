"""Tests for the sync CLI commands."""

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


def test_sync_all_runs_all_targets():
    def mock_sync_git():
        print("Mock syncing git")

    def mock_sync_dvc():
        print("Mock syncing dvc")

    def mock_sync_overleaf():
        print("Mock syncing overleaf")

    with patch("calkit.cli.sync.sync_git", mock_sync_git):
        with patch("calkit.cli.sync.sync_dvc", mock_sync_dvc):
            with patch("calkit.cli.overleaf.sync", mock_sync_overleaf):
                result = runner.invoke(app, ["sync", "all"])
                assert result.exit_code == 0
                assert "Syncing git..." in result.output
                assert "Mock syncing git" in result.output
                assert "Syncing dvc..." in result.output
                assert "Mock syncing dvc" in result.output
                assert "Syncing overleaf..." in result.output
                assert "Mock syncing overleaf" in result.output


def test_sync_all_reports_target_failures():
    def mock_sync_git():
        print("Mock syncing git")

    def mock_sync_dvc():
        raise RuntimeError("dvc is broken")

    with patch("calkit.cli.sync.sync_git", mock_sync_git):
        with patch("calkit.cli.sync.sync_dvc", mock_sync_dvc):
            with patch("calkit.cli.overleaf.sync"):
                result = runner.invoke(app, ["sync", "all"])
                assert result.exit_code == 1
                assert "Syncing git..." in result.output
                assert "Mock syncing git" in result.output
                assert "Syncing dvc..." in result.output
                assert "Failed to sync dvc: dvc is broken" in result.output


def test_sync_overleaf_is_accessible():
    # Since we can't easily mock the entire overleaf sync environment here
    # without duplicating test_overleaf.py, we just test that the command
    # is registered and displays its help correctly.
    result = runner.invoke(app, ["sync", "overleaf", "--help"])
    assert result.exit_code == 0
    assert "Sync folders with Overleaf" in result.output


def test_sync_import_kept_in_dvc(tmp_dir, monkeypatch):
    import git

    import calkit

    repo = git.Repo.init(".")
    with open("declared.csv.dvc", "w") as f:
        f.write("outs:\n- md5: abc\n  path: declared.csv\n  remote: r\n")
    with open("bare.csv.dvc", "w") as f:
        f.write(
            "frozen: true\n"
            "deps:\n"
            "- path: data/raw.csv\n"
            "  repo:\n"
            "    url: git@github.com:owner/repo.git\n"
            "    rev: dev\n"
            f"    rev_lock: {'a' * 40}\n"
            "outs:\n"
            "- md5: abc\n"
            "  path: bare.csv\n"
        )
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "datasets": [
                    {
                        "path": "declared.csv",
                        "imported_from": {
                            "project": "someone/project",
                            "path": "declared.csv",
                        },
                    }
                ]
            },
            f,
        )
    repo.git.add("-A")
    actor = git.Actor("Tester", "t@example.com")
    repo.index.commit("init", author=actor, committer=actor)
    fetched = []

    def fetch(imported_from, dest_path, source_entry=None):
        fetched.append((imported_from, dest_path))
        with open(dest_path + ".dvc", "a") as f:
            f.write("# Updated\n")
        return imported_from, {"git_rev": "b" * 40}

    monkeypatch.setattr(calkit.provenance, "fetch", fetch)
    # What 'calkit import dataset' brought in names no repo to refresh from
    res = runner.invoke(app, ["sync", "import", "declared.csv", "--no-commit"])
    assert res.exit_code != 0
    assert "calkit import dataset" in res.output
    assert not fetched
    # What 'dvc import' brought in is refreshed from what its .dvc file
    # names, with no entry in calkit.yaml or the lock file made for it
    res = runner.invoke(app, ["sync", "import", "bare.csv", "--no-commit"])
    assert res.exit_code == 0, res.output
    assert fetched == [
        (
            {
                "git_repo_url": "git@github.com:owner/repo.git",
                "path": "data/raw.csv",
                "git_ref": "dev",
            },
            "bare.csv",
        )
    ]
    assert "Updated bare.csv" in res.output
    assert repo.git.diff("--cached", "--name-only") == "bare.csv.dvc"
    assert calkit.provenance.read_import_locks() == {}
    assert (
        calkit.provenance.find_artifact(calkit.load_calkit_info(), "bare.csv")
        is None
    )
    # Not with --all, which is for what calkit.yaml records
    fetched.clear()
    res = runner.invoke(app, ["sync", "import", "--all", "--no-commit"])
    assert res.exit_code != 0
    assert "Skipped declared.csv" in res.output
    assert not fetched
    res = runner.invoke(app, ["sync", "import", "nothing.csv", "--no-commit"])
    assert res.exit_code != 0
    assert "Nothing recorded at 'nothing.csv'" in res.output

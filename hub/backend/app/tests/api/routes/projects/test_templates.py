"""Tests for what a project started from a template looks like."""


def test_clear_template_pipeline_outputs(tmp_path) -> None:
    # A project started from a template hasn't run the pipeline yet.
    from app.api.routes.projects.core import _clear_template_pipeline_outputs

    repo_dir = tmp_path / "repo"
    (repo_dir / "figures").mkdir(parents=True)
    (repo_dir / "results").mkdir()
    (repo_dir / "paper").mkdir()
    (repo_dir / "figures" / "plot.png").write_bytes(b"png")
    (repo_dir / "results" / "summary.json").write_text("{}")
    (repo_dir / "paper" / "paper.tex").write_text("\\documentclass{a}")
    # The template's own source, which the project is meant to keep
    (repo_dir / "scripts").mkdir()
    (repo_dir / "scripts" / "plot.py").write_text("print('hi')")
    (repo_dir / "dvc.lock").write_text(
        "schema: '2.0'\n"
        "stages:\n"
        "  plot:\n"
        "    cmd: python scripts/plot.py\n"
        "    deps:\n"
        "      - path: scripts/plot.py\n"
        "    outs:\n"
        "      - path: figures/plot.png\n"
        "        hash: md5\n"
        "      - path: results\n"
        "        hash: md5\n"
        "  paper:\n"
        "    cmd: latexmk paper/paper.tex\n"
        "    outs:\n"
        "      - path: paper/paper.pdf\n"
        "        hash: md5\n"
    )
    removed = _clear_template_pipeline_outputs(str(repo_dir))
    # The record of the template's run goes, which is what says this
    # project's pipeline hasn't been run
    assert not (repo_dir / "dvc.lock").exists()
    assert "dvc.lock" in removed
    # So do its results, file or directory
    assert not (repo_dir / "figures" / "plot.png").exists()
    assert not (repo_dir / "results").exists()
    # An output that was never in the tree (DVC-tracked, so not cloned)
    # is simply nothing to remove
    assert "paper/paper.pdf" not in removed
    # The source the project is starting from stays
    assert (repo_dir / "scripts" / "plot.py").read_text() == "print('hi')"
    assert (repo_dir / "paper" / "paper.tex").exists()
    # Nothing to do for a project not started from a template
    assert _clear_template_pipeline_outputs(str(repo_dir)) == []


def test_copy_template_dir(tmp_path) -> None:
    import git
    import pytest
    from fastapi import HTTPException

    from app.api.routes.projects.core import _copy_template_dir

    # A template kept in a folder of its repo, among others
    src = tmp_path / "src"
    (src / "examples" / "one" / "scripts").mkdir(parents=True)
    (src / "examples" / "two").mkdir()
    (src / "examples" / "one" / "calkit.yaml").write_text("name: one\n")
    (src / "examples" / "one" / "scripts" / "run.py").write_text("print(1)")
    (src / "examples" / "two" / "calkit.yaml").write_text("name: two\n")
    (src / "README.md").write_text("# All of them\n")
    # Links, which could point anywhere on the server copying them
    secret = tmp_path / "secret.txt"
    secret.write_text("secret")
    (src / "examples" / "one" / "leak.txt").symlink_to(secret)
    (src / "examples" / "one" / "leaks").symlink_to(tmp_path)
    (src / "examples" / "out").symlink_to(tmp_path)
    template_repo = git.Repo.init(src)
    template_repo.git.add("-A")
    template_repo.git.commit(
        ["-m", "Add", "--author", "T <t@example.com>"],
        env={
            "GIT_COMMITTER_NAME": "T",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        },
    )
    dest = tmp_path / "dest"
    dest.mkdir()
    rev = _copy_template_dir(f"file://{src}", "examples/one", str(dest))
    # Only its folder's files come, at the repo's commit
    assert rev == template_repo.head.commit.hexsha
    assert sorted(
        str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file()
    ) == ["calkit.yaml", "scripts/run.py"]
    assert (dest / "calkit.yaml").read_text() == "name: one\n"
    # Links are left out, and a folder that is one isn't a template
    assert not (dest / "leak.txt").exists()
    assert not (dest / "leaks").exists()
    with pytest.raises(HTTPException) as exc:
        _copy_template_dir(f"file://{src}", "examples/out", str(dest))
    assert exc.value.status_code == 404
    # A folder the repo doesn't have is the template's problem
    with pytest.raises(HTTPException) as exc:
        _copy_template_dir(f"file://{src}", "examples/none", str(dest))
    assert exc.value.status_code == 404

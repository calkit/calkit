"""Tests for ``calkit.marimo``."""

import calkit.marimo


def test_find_project_dir(tmp_path):
    (tmp_path / "calkit.yaml").write_text("name: p\n")
    nested = tmp_path / "nbs" / "deep"
    nested.mkdir(parents=True)
    assert calkit.marimo.find_project_dir(nested) == tmp_path.resolve()
    assert calkit.marimo.find_project_dir(tmp_path) == tmp_path.resolve()
    # Outside a notebook, marimo can't say which file is running
    assert calkit.marimo.get_notebook_path() is None

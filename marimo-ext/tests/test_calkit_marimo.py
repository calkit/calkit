"""Tests for ``calkit_marimo``."""

import json
import os
import stat
import sys
import types

import calkit_marimo


def test_calkit_marimo(tmp_path, monkeypatch):
    (tmp_path / "calkit.yaml").write_text("name: p\n")
    nested = tmp_path / "nbs" / "deep"
    nested.mkdir(parents=True)
    assert calkit_marimo.find_project_dir(nested) == tmp_path.resolve()
    assert calkit_marimo.find_project_dir(tmp_path) == tmp_path.resolve()
    # Outside a notebook, or without marimo, it can't say which file is
    # running, and inside one, marimo's context says
    assert calkit_marimo.get_notebook_path() is None
    context = types.ModuleType("marimo._runtime.context")
    globals_ = {"__file__": str(nested / "fit.py")}
    context.get_context = lambda: types.SimpleNamespace(globals=globals_)
    for name in ["marimo", "marimo._runtime"]:
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "marimo._runtime.context", context)
    assert calkit_marimo.get_notebook_path() == (nested / "fit.py").resolve()
    # Calkit runs without the notebook's own environment, e.g., marimo's
    # sandbox, which comes first on its PATH
    env_dir = tmp_path / "sandbox"
    other_dir = str(tmp_path / "other")
    monkeypatch.setattr(sys, "prefix", str(env_dir))
    monkeypatch.setenv("VIRTUAL_ENV", str(env_dir))
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(env_dir / "bin"), other_dir])
    )
    env = calkit_marimo.get_run_env()
    assert env["PATH"] == other_dir
    assert "VIRTUAL_ENV" not in env
    monkeypatch.setattr(sys, "prefix", sys.base_prefix)
    assert calkit_marimo.get_run_env()["VIRTUAL_ENV"] == str(env_dir)
    # Without Calkit on this machine, there's nothing to run
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert calkit_marimo.get_run_cmd() is None
    assert calkit_marimo.get_outputs(nested / "fit.py", tmp_path) == []
    # With it, the pipeline runs with it, and it lists what a notebook saves
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    outputs = [{"kind": "value", "variable_name": "k", "saved_value": 1.5}]
    script = (
        f"import json, sys\n"
        f"assert sys.argv[1:] == ['nb', 'outputs', '--json', 'nbs/fit.py']\n"
        f"print(json.dumps({outputs!r}))\n"
    )
    if os.name == "nt":
        (bin_dir / "calkit_fake.py").write_text(script)
        (bin_dir / "calkit.bat").write_text(
            f'@"{sys.executable}" "%~dp0calkit_fake.py" %*\n'
        )
    else:
        fake = bin_dir / "calkit"
        fake.write_text(f"#!{sys.executable}\n" + script)
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(bin_dir))
    cmd = calkit_marimo.get_run_cmd(overleaf=True)
    assert cmd is not None and cmd[1:] == ["run", "--overleaf"]
    assert calkit_marimo.get_run_cmd()[1:] == ["run"]
    got = calkit_marimo.get_outputs(tmp_path / "nbs" / "fit.py", tmp_path)
    assert got == json.loads(json.dumps(outputs))

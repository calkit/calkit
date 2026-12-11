import json
import os
import shutil
import sys
from pathlib import Path

import pytest
import typer

import calkit.cli.check
import calkit.environments.renv as renv
from calkit.environments import get_implied_requirements

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="Fakes programs with shell scripts"
)


@pytest.fixture
def fake_r(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def write(path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{text}\n")
        path.chmod(0o755)
        return path

    def add_rscript(folder: str, version: str) -> Path:
        # Rewrites what restoring does, and says the project is out of sync,
        # as renv does if R's version differs from the lock's
        return write(
            tmp_path / folder / "Rscript",
            f'echo "{folder} $*" >> {tmp_path}/log\n'
            f'case "$*" in\n'
            f'*--version*) echo "Rscript (R) version {version} (2026)";;\n'
            "*restore*) echo rewritten > renv/activate.R;;\n"
            "*snapshot*) echo relocked > renv.lock;;\n"
            "*status*) printf FALSE;;\n"
            "esac",
        )

    def add_rig(installed: dict[str, str], can_add: str | None = None) -> None:
        def entry(version: str, folder: str) -> dict:
            return {
                "version": version,
                "binary": str(tmp_path / folder / "R"),
            }

        listed = json.dumps([entry(v, f) for v, f in installed.items()])
        added = json.dumps(entry(can_add, "added")) if can_add else ""
        write(
            tmp_path / "bin" / "rig",
            f'echo "rig $*" >> {tmp_path}/log\n'
            'case "$*" in\nadd*--help) echo "--without-path"; exit;; esac\n'
            f"case $1 in\nlist) echo '{listed}';;\n"
            f"add) [ -n '{added}' ] && echo '{added}';;\nesac",
        )

    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("RIG_MODE", raising=False)
    renv.get_r_version.cache_clear()
    renv.can_use_rig.cache_clear()
    env_dir = tmp_path / "env"
    (env_dir / "renv").mkdir(parents=True)
    (env_dir / "renv" / "activate.R").write_text("original")
    (env_dir / "DESCRIPTION").write_text("Package: p\nImports: S7, stats\n")
    lock = {"R": {"Version": "4.5.2"}, "Packages": {"S7": {}, "renv": {}}}
    (env_dir / "renv.lock").write_text(json.dumps(lock))
    yield tmp_path, env_dir, add_rscript, add_rig
    renv.get_r_version.cache_clear()
    renv.can_use_rig.cache_clear()


def test_find_rscript(fake_r) -> None:
    tmp_path, env_dir, add_rscript, add_rig = fake_r
    find = renv.find_rscript
    assert renv.satisfies("4.5.2", "4.5")
    assert not renv.satisfies("4.50.2", "4.5")
    # None can be had
    if shutil.which("Rscript") is None:
        assert find(str(env_dir)) is None
    # The locked version wherever it is, and never another minor version's
    on_path = str(add_rscript("bin", "4.6.2"))
    assert find(str(env_dir), install=True) is None
    assert renv.get_required_app({"path": f"{env_dir}/DESCRIPTION"}) == "rig"
    user = str(add_rscript("user", "4.5.2"))
    add_rig({"4.6.2": "bin", "4.5.2": "user"})
    assert find(str(env_dir)) == user
    # One that's declared instead
    assert find(str(env_dir), "4.6") == on_path
    # Installed if it's missing, but only if asked
    added = str(add_rscript("added", "4.5.2"))
    add_rig({}, can_add="4.5.2")
    assert find(str(env_dir)) is None
    assert find(str(env_dir), install=True) == added
    log = (tmp_path / "log").read_text()
    assert "rig add --user --no-default --without-path 4.5.2 --json" in log
    # A patch version does unless that's what's declared, wherever it is, so
    # nothing is installed for it
    (tmp_path / "log").write_text("")
    add_rig({}, can_add="4.5.2")
    add_rscript("bin", "4.5.1")
    renv.get_r_version.cache_clear()
    assert find(str(env_dir), install=True) == on_path
    assert "rig add --user" not in (tmp_path / "log").read_text()
    assert find(str(env_dir), "4.5.2", install=True) == added
    add_rscript("bin", "4.6.2")
    renv.get_r_version.cache_clear()
    other = str(add_rscript("other", "4.5.0"))
    add_rig({"4.5.0": "other"})
    assert find(str(env_dir), install=True) == other
    # rig failing, being too old, and being something else are told apart
    add_rig({})
    assert find(str(env_dir), install=True) is None
    assert "rig add 4.5.2" in renv.describe_missing_r(str(env_dir))
    (tmp_path / "bin" / "rig").write_text("#!/bin/sh\necho Jane Doe\n")
    renv.can_use_rig.cache_clear()
    assert find(str(env_dir), install=True) is None
    assert "update rig" in renv.describe_missing_r(str(env_dir))
    (tmp_path / "bin" / "rig").unlink()
    assert "calkit install rig" in renv.describe_missing_r(str(env_dir))
    (env_dir / "renv.lock").unlink()
    assert find(str(env_dir)) == on_path


def test_get_required_app(fake_r) -> None:
    _, env_dir, add_rscript, add_rig = fake_r
    env = {"kind": "renv", "path": f"{env_dir}/DESCRIPTION"}

    def required() -> list[str]:
        renv.get_r_version.cache_clear()
        renv.can_use_rig.cache_clear()
        return list(get_implied_requirements({}, [("r", env)], []).values())

    add_rscript("bin", "4.5.1")
    assert required() == ["Rscript"]
    env["r"] = "4.5.2"
    assert required() == ["rig"]
    del env["r"]
    add_rscript("bin", "4.6.2")
    assert required() == ["rig"]
    # An R that isn't locked needs only to be there
    os.remove(env_dir / "renv.lock")
    assert required() == ["Rscript"]


def test_check_renv_keeps_lock(fake_r) -> None:
    _, env_dir, add_rscript, add_rig = fake_r
    lock = (env_dir / "renv.lock").read_text()

    def check(**kwargs: str) -> None:
        renv.get_r_version.cache_clear()
        renv.can_use_rig.cache_clear()
        calkit.cli.check.check_renv(f"{env_dir}/DESCRIPTION", **kwargs)

    # Another patch version isn't a reason to lock again
    add_rscript("bin", "4.5.1")
    check()
    assert (env_dir / "renv.lock").read_text() == lock
    assert (env_dir / "renv" / "activate.R").read_text() == "original"
    # Another minor version can't be used at all
    add_rscript("bin", "4.6.2")
    with pytest.raises(typer.Exit):
        check()
    assert (env_dir / "renv.lock").read_text() == lock
    # Unless it's declared
    check(r_version="4.6")
    assert (env_dir / "renv.lock").read_text() == "relocked\n"
    # So is a package being declared
    (env_dir / "renv.lock").write_text(lock)
    add_rscript("bin", "4.5.1")
    (env_dir / "DESCRIPTION").write_text("Package: p\nImports: S7, dplyr\n")
    check()
    assert (env_dir / "renv.lock").read_text() == "relocked\n"

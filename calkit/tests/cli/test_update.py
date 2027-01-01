"""Tests for ``cli.update``."""

import json
import os
import shutil
import subprocess
import sys
import zipfile

import git
import nbformat
import pytest
from typer.testing import CliRunner

import calkit
import calkit.docker
import calkit.environments.docker
import calkit.releases
import calkit.resources
from calkit.cli.update import update_app

runner = CliRunner()


def test_update_project_config(tmp_dir, monkeypatch):
    # These all write bundled resources, so none should touch the network
    def fail(*args, **kwargs):
        raise AssertionError("Should not make any HTTP requests")

    import requests

    monkeypatch.setattr(requests.Session, "request", fail)
    subprocess.check_call(["calkit", "init"])
    result = runner.invoke(update_app, ["devcontainer"])
    assert result.exit_code == 0
    with open(os.path.join(".devcontainer", "devcontainer.json")) as f:
        assert f.read() == calkit.resources.make_devcontainer_spec({})
    result = runner.invoke(update_app, ["vscode-config"])
    assert result.exit_code == 0
    for fname in calkit.resources.VSCODE_FNAMES:
        with open(os.path.join(".vscode", fname)) as f:
            assert json.load(f) == calkit.resources.load_json("vscode", fname)
    result = runner.invoke(update_app, ["github-actions"])
    assert result.exit_code == 0
    with open(os.path.join(".github", "workflows", "run-calkit.yml")) as f:
        assert f.read() == calkit.resources.render_github_actions_workflow()
    repo = calkit.git.get_repo()
    assert repo.git.ls_files(".devcontainer")
    assert repo.git.ls_files(".vscode")
    assert repo.git.ls_files(".github")
    assert not repo.git.status("--porcelain")
    # All three should be safe to rerun
    assert runner.invoke(update_app, ["devcontainer"]).exit_code == 0
    assert runner.invoke(update_app, ["vscode-config"]).exit_code == 0
    assert runner.invoke(update_app, ["github-actions"]).exit_code == 0
    assert not repo.git.status("--porcelain")
    # A project with a Julia environment gets Julia installed too
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {"jl": {"kind": "julia", "julia": "1.11"}}
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    assert runner.invoke(update_app, ["devcontainer"]).exit_code == 0
    with open(os.path.join(".devcontainer", "devcontainer.json")) as f:
        assert json.load(f) == calkit.resources.load_json(
            "devcontainer", calkit.resources.DEVCONTAINER_FNAME
        )
    # A project that builds LaTeX with TeX Live builds that way in the
    # editor too, in the container or not
    ck_info["environments"] = {"tex": {"kind": "texlive"}}
    ck_info["pipeline"] = {
        "stages": {
            "build-paper": {
                "kind": "latex",
                "target_path": "paper/main.tex",
                "environment": "tex",
            }
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    assert runner.invoke(update_app, ["vscode-config"]).exit_code == 0
    assert runner.invoke(update_app, ["devcontainer"]).exit_code == 0
    with open(os.path.join(".vscode", "settings.json")) as f:
        settings = json.load(f)
    with open(os.path.join(".devcontainer", "devcontainer.json")) as f:
        in_container = json.load(f)["customizations"]["vscode"]["settings"]
    for s in [settings, in_container]:
        assert s["latex-workshop.docker.enabled"] is False
        assert s["latex-workshop.latex.tools"][0]["args"][:3] == [
            "latex",
            "build",
            "--as-stage",
        ]
    assert repo.git.log("-1", "--format=%s") == "Update devcontainer"
    assert not repo.git.status("--porcelain", "--", ".vscode", ".devcontainer")


def test_update_dataset(tmp_dir):
    from datetime import date

    from calkit.models.core import ProjectInfo

    subprocess.check_call(["calkit", "init"])
    # A DOI is normalized and the date is kept as a date, not a string
    result = runner.invoke(
        update_app,
        [
            "dataset",
            "data/a.csv",
            "--imported-from-doi",
            "https://doi.org/10.5281/zenodo.1234567",
            "--imported-from-date",
            "2026-01-02",
        ],
    )
    assert result.exit_code == 0, result.output
    ck_info = calkit.load_calkit_info()
    assert ck_info["datasets"] == [
        {
            "path": "data/a.csv",
            "imported_from": {
                "doi": "10.5281/zenodo.1234567",
                "date": date(2026, 1, 2),
            },
        }
    ]
    # A branch in the deprecated 'rev' is still the mistake worth
    # catching --- what moves goes in 'ref'
    result = runner.invoke(
        update_app,
        [
            "dataset",
            "data/b.csv",
            "--imported-from-git-url",
            "https://github.com/a/b",
            "--imported-from-git-rev",
            "main",
        ],
    )
    assert result.exit_code != 0
    assert "commit hash" in result.output
    # A repo alone is a complete declaration: what it resolves to is
    # recorded in .calkit/imports.json by 'calkit sync import', not here
    result = runner.invoke(
        update_app,
        [
            "dataset",
            "data/b.csv",
            "--imported-from-git-url",
            "https://github.com/a/b",
            "--imported-from-git-ref",
            "main",
            "--imported-from-git-path",
            "data/x.csv",
        ],
    )
    assert result.exit_code == 0, result.output
    ck_info = calkit.load_calkit_info()
    assert ck_info["datasets"][1]["imported_from"] == {
        "git_repo_url": "https://github.com/a/b",
        "path": "data/x.csv",
        "git_ref": "main",
    }
    # Only one source, and the extras need a source to go with
    result = runner.invoke(
        update_app,
        [
            "dataset",
            "data/c.csv",
            "--imported-from-url",
            "https://x.org/c.csv",
            "--imported-from-doi",
            "10.5281/zenodo.1",
        ],
    )
    assert result.exit_code != 0
    assert "only one of" in result.output
    result = runner.invoke(
        update_app,
        ["dataset", "data/c.csv", "--imported-from-date", "2026-01-02"],
    )
    assert result.exit_code != 0
    assert "go with one of" in result.output
    # Existing entries are updated in place, and a stage can be set alone
    result = runner.invoke(
        update_app, ["dataset", "data/a.csv", "--stage", "fetch"]
    )
    assert result.exit_code == 0, result.output
    ck_info = calkit.load_calkit_info()
    assert ck_info["datasets"][0]["stage"] == "fetch"
    assert ck_info["datasets"][0]["imported_from"]["doi"] == (
        "10.5281/zenodo.1234567"
    )
    assert len(ck_info["datasets"]) == 2
    # An import can't be added to a dataset someone collected
    ck_info["datasets"].append(
        {"path": "data/raw.csv", "created_by": {"email": "me@x.edu"}}
    )
    calkit.save_calkit_info(ck_info)
    result = runner.invoke(
        update_app,
        ["dataset", "data/raw.csv", "--imported-from-url", "https://x"],
    )
    assert result.exit_code != 0
    assert "cannot also be imported" in result.output
    ck_info = calkit.load_calkit_info()
    assert "imported_from" not in ck_info["datasets"][2]
    # Someone can be named as having collected a dataset, and drawn a figure
    for kind in ["dataset", "figure"]:
        result = runner.invoke(
            update_app,
            [
                kind,
                f"{kind}s/mine",
                "--created-by-name",
                "Pat Lee",
                "--created-by-email",
                "pat@x.edu",
            ],
        )
        assert result.exit_code == 0, result.output
    ck_info = calkit.load_calkit_info()
    assert ck_info["datasets"][3] == {
        "path": "datasets/mine",
        "created_by": {"email": "pat@x.edu", "name": "Pat Lee"},
    }
    assert ck_info["figures"][0]["created_by"]["name"] == "Pat Lee"
    # But not for an imported one
    result = runner.invoke(
        update_app,
        ["dataset", "data/a.csv", "--created-by-email", "pat@x.edu"],
    )
    assert result.exit_code != 0
    assert "cannot also be imported" in result.output
    ck_info = calkit.load_calkit_info()
    # What was written validates as a whole, dates included
    info = ProjectInfo.model_validate(ck_info)
    assert info.datasets[0].imported_from.date == date(2026, 1, 2)


def test_update_github_actions(tmp_dir, monkeypatch):
    subprocess.check_call(["calkit", "init"])
    workflow_dir = os.path.join(".github", "workflows")
    ref = calkit.resources.get_action_ref()
    # A project that mentions Calkit in an unrelated workflow should get its
    # own, and that workflow should be left alone
    os.makedirs(workflow_dir, exist_ok=True)
    other_fpath = os.path.join(workflow_dir, "docs.yml")
    other_txt = "name: Docs\njobs:\n  main:\n    steps:\n      - run: calkit\n"
    with open(other_fpath, "w") as f:
        f.write(other_txt)
    assert runner.invoke(update_app, ["github-actions"]).exit_code == 0
    with open(other_fpath) as f:
        assert f.read() == other_txt
    out_fpath = os.path.join(workflow_dir, "run-calkit.yml")
    with open(out_fpath) as f:
        assert f.read() == calkit.resources.render_github_actions_workflow()
    # A workflow written by an older version of Calkit, which is still the
    # example, should be replaced outright so it picks up any other changes
    # to it, wherever it lives
    os.remove(out_fpath)
    old_fpath = os.path.join(workflow_dir, "run.yml")
    with open(old_fpath, "w") as f:
        f.write(
            calkit.resources.render_github_actions_workflow(version="0.1.0")
        )
    assert runner.invoke(update_app, ["github-actions"]).exit_code == 0
    assert not os.path.isfile(out_fpath)
    with open(old_fpath) as f:
        assert f.read() == calkit.resources.render_github_actions_workflow()
    # A customized workflow, here one still pointing at the action's previous
    # home, should only have its action ref updated
    custom_txt = (
        "name: Run pipeline\n"
        "jobs:\n"
        "  main:\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - uses: calkit/run-action@v2\n"
        "        with:\n"
        "          extra-args: --no-check\n"
        "      - run: echo custom\n"
    )
    with open(old_fpath, "w") as f:
        f.write(custom_txt)
    assert runner.invoke(update_app, ["github-actions"]).exit_code == 0
    with open(old_fpath) as f:
        updated_txt = f.read()
    assert updated_txt == custom_txt.replace("calkit/run-action@v2", ref)
    # Rerunning should be a no-op, and shouldn't leave anything uncommitted
    repo = calkit.git.get_repo()
    repo.git.add(".github")
    repo.git.commit(["-m", "Add workflows"])
    assert runner.invoke(update_app, ["github-actions"]).exit_code == 0
    with open(old_fpath) as f:
        assert f.read() == updated_txt
    assert not repo.git.status("--porcelain")
    # A new workflow can run only when started, and stays that way when
    # it's updated later without saying what runs it
    os.remove(old_fpath)
    on_demand_txt = calkit.resources.render_github_actions_workflow(
        on=["workflow_dispatch"]
    )
    assert (
        runner.invoke(
            update_app, ["github-actions", "--on", "workflow_dispatch"]
        ).exit_code
        == 0
    )
    with open(out_fpath) as f:
        assert f.read() == on_demand_txt
    assert runner.invoke(update_app, ["github-actions"]).exit_code == 0
    with open(out_fpath) as f:
        assert f.read() == on_demand_txt
    # A customized one can have what runs it changed too
    with open(out_fpath, "w") as f:
        f.write(custom_txt.replace("jobs:", "on: push\njobs:"))
    assert (
        runner.invoke(
            update_app,
            ["github-actions", "--on", "push", "--on", "workflow_dispatch"],
        ).exit_code
        == 0
    )
    with open(out_fpath) as f:
        workflow = calkit.ryaml.load(f)
    assert workflow["on"] == {"push": None, "workflow_dispatch": None}
    assert workflow["jobs"]["main"]["steps"][-1] == {"run": "echo custom"}
    # Every workflow that uses a Calkit action is repinned, not only the
    # first by name, but triggers are only set on the one that runs the
    # pipeline, which is the one Calkit writes
    with open(out_fpath, "w") as f:
        f.write(updated_txt.replace(ref, "calkit/calkit/actions/run@v0.1.0"))
    pages_fpath = os.path.join(workflow_dir, "pages.yml")
    pages_txt = custom_txt.replace("jobs:", "on: push\njobs:")
    with open(pages_fpath, "w") as f:
        f.write(pages_txt)
    monkeypatch.setattr(calkit.resources, "ACTION_NAMES", ["run", "check"])
    check_fpath = os.path.join(workflow_dir, "check.yml")
    check_txt = (
        "on: pull_request\n"
        "jobs:\n"
        "  check:\n"
        "    steps:\n"
        "      - uses: calkit/calkit/actions/check@v0.1.0\n"
    )
    with open(check_fpath, "w") as f:
        f.write(check_txt)
    assert (
        runner.invoke(
            update_app, ["github-actions", "--on", "workflow_dispatch"]
        ).exit_code
        == 0
    )
    with open(out_fpath) as f:
        txt = f.read()
    assert ref in txt
    assert calkit.ryaml.load(txt)["on"] == {"workflow_dispatch": None}
    with open(pages_fpath) as f:
        assert f.read() == pages_txt.replace("calkit/run-action@v2", ref)
    with open(check_fpath) as f:
        assert f.read() == check_txt.replace(
            "check@v0.1.0", "check@" + ref.partition("@")[2]
        )
    assert not repo.git.status(
        "--porcelain", out_fpath, pages_fpath, check_fpath
    )
    # Without that one, which runs the pipeline is ambiguous, so triggers
    # aren't set on either, but they're still repinned
    os.rename(out_fpath, os.path.join(workflow_dir, "run.yml"))
    result = runner.invoke(update_app, ["github-actions", "--on", "push"])
    assert result.exit_code != 0
    assert "(pages.yml, run.yml)" in result.output
    assert runner.invoke(update_app, ["github-actions"]).exit_code == 0
    assert not os.path.isfile(out_fpath)
    # A run-calkit.yml that doesn't run the action isn't replaced by one
    # that does
    os.remove(os.path.join(workflow_dir, "run.yml"))
    os.remove(pages_fpath)
    with open(out_fpath, "w") as f:
        f.write(check_txt)
    result = runner.invoke(update_app, ["github-actions"])
    assert result.exit_code != 0
    assert "doesn't run the Calkit action" in result.output
    assert "Writing" not in result.output
    with open(out_fpath) as f:
        assert f.read() == check_txt


def test_update_uv_env(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(
        [
            "calkit",
            "new",
            "uv-env",
            "-n",
            "myenv",
            "--python",
            "3.13",
            "--no-check",
            "requests",
        ]
    )
    subprocess.check_call(
        [
            "calkit",
            "update",
            "uv-env",
            "-n",
            "myenv",
            "--add",
            "numpy",
            "--no-check",
        ]
    )
    subprocess.check_call(
        [
            "calkit",
            "update",
            "uv-env",
            "-n",
            "myenv",
            "--rm",
            "numpy",
            "--no-check",
        ]
    )


def test_update_conda_env(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    with open("environment.yml", "w") as f:
        calkit.ryaml.dump(
            {
                "name": "test",
                "channels": ["conda-forge"],
                "dependencies": ["python", "requests", {"pip": ["httpx"]}],
            },
            f,
        )
    subprocess.check_call(
        [
            "calkit",
            "new",
            "conda-env",
            "-n",
            "myenv",
            "--path",
            "environment.yml",
            "--no-check",
        ]
    )
    subprocess.check_call(
        [
            "calkit",
            "update",
            "conda-env",
            "-n",
            "myenv",
            "--add",
            "numpy",
            "--no-check",
        ]
    )
    with open("environment.yml") as f:
        spec = calkit.ryaml.load(f)
    conda_deps = [d for d in spec["dependencies"] if isinstance(d, str)]
    assert "numpy" in conda_deps
    subprocess.check_call(
        [
            "calkit",
            "update",
            "conda-env",
            "-n",
            "myenv",
            "--rm",
            "numpy",
            "--no-check",
        ]
    )
    with open("environment.yml") as f:
        spec = calkit.ryaml.load(f)
    conda_deps = [d for d in spec["dependencies"] if isinstance(d, str)]
    assert "numpy" not in conda_deps
    # Test pip add/remove
    subprocess.check_call(
        [
            "calkit",
            "update",
            "conda-env",
            "-n",
            "myenv",
            "--add-pip",
            "rich",
            "--no-check",
        ]
    )
    with open("environment.yml") as f:
        spec = calkit.ryaml.load(f)
    pip_dict = next(
        d for d in spec["dependencies"] if isinstance(d, dict) and "pip" in d
    )
    assert "rich" in pip_dict["pip"]
    subprocess.check_call(
        [
            "calkit",
            "update",
            "conda-env",
            "-n",
            "myenv",
            "--rm-pip",
            "rich",
            "--no-check",
        ]
    )
    with open("environment.yml") as f:
        spec = calkit.ryaml.load(f)
    pip_dict = next(
        d for d in spec["dependencies"] if isinstance(d, dict) and "pip" in d
    )
    assert "rich" not in pip_dict["pip"]


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Julia env init fails on Windows GHA runners (Pkg stdlib missing)",
)
@pytest.mark.needs("juliaup")
def test_update_environment(tmp_dir):
    # Test we can update an environment
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(
        ["calkit", "new", "julia-env", "-n", "main", "--julia", "1.11"]
    )
    # Note we add Example, the registry's trivial test package, since nothing
    # here depends on which package is added, and heavier ones cost tens of
    # seconds each to download and precompile
    subprocess.check_call(
        [
            "calkit",
            "update",
            "env",
            "-n",
            "main",
            "--add",
            "Example",
        ]
    )
    with open("Project.toml") as f:
        assert "Example" in f.read()


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "calkit.cli.update.os.path.expanduser",
        lambda p: str(tmp_path) if p == "~" else p,
    )
    return tmp_path


def test_update_agent_skills_copies_bundled_skills(fake_home):
    skills_dir = fake_home / ".agents" / "skills"
    result = runner.invoke(update_app, ["agent-skills", "--copy"])
    assert result.exit_code == 0
    assert (skills_dir / "calkit-add-pipeline-stage" / "SKILL.md").exists()
    assert (skills_dir / "calkit-conventions" / "SKILL.md").exists()
    assert (skills_dir / "calkit-create-pipeline" / "SKILL.md").exists()


def test_update_agent_skills_renames_skill_name_in_frontmatter(fake_home):
    skills_dir = fake_home / ".agents" / "skills"
    result = runner.invoke(update_app, ["agent-skills", "--copy"])
    assert result.exit_code == 0
    # Each installed SKILL.md should have its name updated to the calkit- prefixed folder name.
    for skill_name in (
        "calkit-conventions",
        "calkit-create-pipeline",
        "calkit-add-pipeline-stage",
    ):
        content = (skills_dir / skill_name / "SKILL.md").read_text()
        assert f"name: {skill_name}" in content
    # Frontmatter must be strict YAML, since Codex skips skills that aren't
    for skill_md in skills_dir.glob("calkit-*/SKILL.md"):
        frontmatter = skill_md.read_text().split("---")[1]
        data = calkit.ryaml.load(frontmatter)
        assert data["name"] == skill_md.parent.name
        assert data["description"]


def test_update_agent_skills_preserves_custom_skill(fake_home):
    skills_dir = fake_home / ".agents" / "skills"
    custom_skill = skills_dir / "my-skill" / "SKILL.md"
    custom_skill.parent.mkdir(parents=True)
    custom_skill.write_text("# Custom\n")
    result = runner.invoke(update_app, ["agent-skills", "--copy"])
    assert result.exit_code == 0
    assert custom_skill.exists()


def test_update_agent_skills_does_not_touch_home_agents_md(fake_home):
    agents_md = fake_home / "AGENTS.md"
    agents_md.write_text("# Existing\n")
    result = runner.invoke(update_app, ["agent-skills", "--copy"])
    assert result.exit_code == 0
    assert agents_md.read_text() == "# Existing\n"


def test_update_agent_skills_supports_quiet_flag(fake_home):
    result = runner.invoke(update_app, ["agent-skills", "--copy", "--quiet"])
    assert result.exit_code == 0


def test_update_agent_skills_can_be_run_twice(fake_home):
    skills_dir = fake_home / ".agents" / "skills"
    result1 = runner.invoke(update_app, ["agent-skills", "--copy"])
    result2 = runner.invoke(update_app, ["agent-skills", "--copy"])
    assert result1.exit_code == 0
    assert result2.exit_code == 0
    # Existing custom files should be preserved by copytree dirs_exist_ok.
    assert (skills_dir / "calkit-conventions" / "SKILL.md").exists()


def test_update_agent_skills_updates_plugins(fake_home, monkeypatch):
    skills_dir = fake_home / ".agents" / "skills"
    runner.invoke(update_app, ["agent-skills", "--copy"])
    custom_skill = skills_dir / "my-skill" / "SKILL.md"
    custom_skill.parent.mkdir(parents=True)
    custom_skill.write_text("# Custom\n")
    calls = []
    added = []

    def call(cmd):
        calls.append(cmd)
        # Codex's marketplace hasn't been added, so updating its plugin fails
        if cmd[0] == "/bin/codex" and "marketplace" in cmd:
            added.append("add" in cmd)
            return 0 if added[-1] else 1
        return 0 if cmd[0] != "/bin/codex" or any(added) else 1

    monkeypatch.setattr("calkit.install.subprocess.call", call)
    logged_in = {"claude": True}
    monkeypatch.setattr(
        "calkit.install.is_agent_logged_in",
        lambda agent, path: logged_in.get(agent, True),
    )
    # Without any agents, the copies are kept
    monkeypatch.setattr("calkit.install.find", lambda app: None)
    result = runner.invoke(update_app, ["agent-skills"])
    assert result.exit_code == 0
    assert "No coding agents updated" in result.output
    assert (skills_dir / "calkit-conventions").is_dir()
    assert not calls
    # With only Claude Code, which doesn't read them, the copies are kept
    monkeypatch.setattr(
        "calkit.install.find",
        lambda app: "/bin/claude" if app == "claude" else None,
    )
    result = runner.invoke(update_app, ["agent-skills"])
    assert result.exit_code == 0, result.output
    assert [c[1:4] for c in calls] == [
        ["plugin", "marketplace", "update"],
        ["plugin", "update", "calkit@calkit"],
    ]
    assert (skills_dir / "calkit-conventions").is_dir()
    # Each agent found gets its plugin updated, or added if that fails, and
    # the copies are removed, but not anyone else's skills
    calls.clear()
    monkeypatch.setattr(
        "calkit.install.find",
        lambda app: f"/bin/{app}" if app in ["claude", "codex"] else None,
    )
    result = runner.invoke(update_app, ["agent-skills"])
    assert result.exit_code == 0, result.output
    assert [c[1:4] for c in calls] == [
        ["plugin", "marketplace", "update"],
        ["plugin", "update", "calkit@calkit"],
        ["plugin", "marketplace", "upgrade"],
        ["plugin", "add", "calkit@calkit"],
        ["plugin", "marketplace", "add"],
        ["plugin", "add", "calkit@calkit"],
    ]
    assert not list(skills_dir.glob("calkit-*"))
    assert custom_skill.exists()
    assert "Removed" in result.output
    # Once Codex's marketplace is there, its plugin is added with the update,
    # and Claude Code not logged in is skipped
    calls.clear()
    logged_in["claude"] = False
    result = runner.invoke(update_app, ["agent-skills"])
    assert result.exit_code == 0, result.output
    assert "'claude auth login'" in result.output
    assert [c[1:4] for c in calls] == [
        ["plugin", "marketplace", "upgrade"],
        ["plugin", "add", "calkit@calkit"],
    ]
    # Found but none updated is a failure, which keeps the copies
    logged_in["claude"] = True
    runner.invoke(update_app, ["agent-skills", "--copy"])
    monkeypatch.setattr("calkit.install.subprocess.call", lambda cmd: 1)
    result = runner.invoke(update_app, ["agent-skills"])
    assert result.exit_code != 0
    assert "Failed to update Calkit plugin in any" in result.output
    assert "calkit install claude" not in result.output
    assert (skills_dir / "calkit-conventions").is_dir()


def test_update_docker_env_registry(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {
        "main": {"kind": "docker", "path": "Dockerfile", "image": "img"}
    }
    calkit.save_calkit_info(ck_info)
    result = runner.invoke(
        update_app, ["docker-env", "-n", "main", "--registry", "ghcr.io"]
    )
    assert result.exit_code == 0, result.output
    assert (
        calkit.load_calkit_info()["environments"]["main"]["registry"]
        == "ghcr.io"
    )
    # A shell can't pass YAML's null, so 'none' is how it's asked for, but
    # what lands in calkit.yaml is the null the field is documented with,
    # not a string that only happens to be read as one
    result = runner.invoke(
        update_app, ["docker-env", "-n", "main", "--registry", "none"]
    )
    assert result.exit_code == 0, result.output
    env = calkit.load_calkit_info()["environments"]["main"]
    assert env["registry"] is None
    assert calkit.environments.docker.resolve_registry_prefix(env) is None
    with open("calkit.yaml") as f:
        assert "registry: none" not in f.read()
    # Nothing to update is a mistake worth reporting, not a no-op
    result = runner.invoke(update_app, ["docker-env", "-n", "main"])
    assert result.exit_code != 0


def test_update_latex_image(tmp_dir, monkeypatch):
    import calkit.cli.check
    from calkit.latex import DEFAULT_LATEX_IMAGE

    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {
        "tex": {"kind": "docker", "image": "ghcr.io/calkit/latex"},
        "old": {"kind": "docker", "image": "ghcr.io/calkit/latex:0.1.0"},
        "full": {"kind": "docker", "image": "texlive/texlive:latest-full"},
        "built": {
            "kind": "docker",
            "path": "Dockerfile",
            "image": "texlive/texlive",
        },
        "other": {"kind": "docker", "image": "python:3.12"},
        "py": {"kind": "uv", "path": "pyproject.toml"},
        # An option defined in place is updated as 'switched.1'; a named one
        # is updated as itself, or not at all
        "switched": {
            "kind": "switch",
            "switch": [
                {
                    "when": [{"os_is": "linux"}],
                    "use": {
                        "kind": "docker",
                        "image": "ghcr.io/calkit/latex:0.1.0",
                    },
                },
                {"use": "other"},
            ],
        },
    }
    calkit.save_calkit_info(ck_info)
    lock_fpath = calkit.environments.docker.get_lock_fpaths("tex")[0]
    os.makedirs(os.path.dirname(lock_fpath))
    with open(lock_fpath, "w") as f:
        json.dump({"RepoDigests": ["sha256:old"]}, f)
    relocked = []
    forced = []
    monkeypatch.setattr(
        calkit.cli.check,
        "check_environment",
        lambda env_name, force=False, **kwargs: (
            relocked.append(env_name),
            forced.append(force),
        ),
    )
    # Environments on Calkit's or TeX Live's image move to the pinned one and
    # are relocked, with stale locks removed so the old image isn't pulled
    # back by its digest
    result = runner.invoke(update_app, ["latex-image"])
    assert result.exit_code == 0, result.output
    envs = calkit.load_calkit_info()["environments"]
    for name in ["tex", "old", "full"]:
        assert envs[name]["image"] == DEFAULT_LATEX_IMAGE
    assert envs["switched"]["switch"][0]["use"]["image"] == DEFAULT_LATEX_IMAGE
    assert envs["switched"]["switch"][1]["use"] == "other"
    assert relocked == ["tex", "old", "full", "switched.1"]
    assert not os.path.exists(lock_fpath)
    # Others are left alone, including one built from a Dockerfile
    assert envs["built"]["image"] == "texlive/texlive"
    assert envs["other"]["image"] == "python:3.12"
    # Once they're pinned there's nothing to do
    relocked.clear()
    result = runner.invoke(update_app, ["latex-image"])
    assert result.exit_code == 0, result.output
    assert "No LaTeX environments to update" in result.output
    assert relocked == []
    # Relocking a Docker env forces a rebuild, as 'update env --lock' does
    forced.clear()
    result = runner.invoke(update_app, ["docker-env", "-n", "tex", "--relock"])
    assert result.exit_code == 0, result.output
    assert relocked == ["tex"]
    assert forced == [True]


def test_update_imported_from_detects_the_kind(tmp_dir):
    # 'calkit update <kind> --imported-from' takes a source written one
    # way and works out which it is, so the VS Code extension's "define
    # source" prompt --- which invites a URL, a project, or prose --- no
    # longer records all three as a URL
    import calkit
    from calkit.cli.update import update_app

    runner = CliRunner()
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump({"figures": [{"path": "f.png", "title": "F"}]}, f)
    cases = {
        "Provided by a colleague": {"description": "Provided by a colleague"},
        "someone/some-project/fig.png": {
            "project": "someone/some-project",
            "path": "fig.png",
        },
        "https://doi.org/10.5281/zenodo.123": {"doi": "10.5281/zenodo.123"},
        "https://github.com/o/r/blob/main/fig.png": {
            "git_repo_url": "https://github.com/o/r.git",
            "path": "fig.png",
            "git_ref": "main",
        },
        "https://example.com/f.png": {"url": "https://example.com/f.png"},
    }
    for written, expected in cases.items():
        result = runner.invoke(
            update_app, ["figure", "f.png", "--imported-from", written]
        )
        assert result.exit_code == 0, result.output
        got = calkit.load_calkit_info()["figures"][0]["imported_from"]
        assert got == expected, written
    # It says where something came from on its own
    result = runner.invoke(
        update_app,
        [
            "figure",
            "f.png",
            "--imported-from",
            "https://x/a",
            "--imported-from-url",
            "https://y/b",
        ],
    )
    assert result.exit_code != 0
    assert "on its own" in result.output


def test_update_hub_creates_repo(tmp_dir, tmp_path_factory, monkeypatch):
    import calkit.dvc
    import calkit.hub

    def git(*args, cwd="."):
        return subprocess.check_output(["git", *args], cwd=cwd, text=True)

    def make_remote(scaffold: bool) -> str:
        bare = str(tmp_path_factory.mktemp("remote") / "repo.git")
        git("init", "-q", "--bare", "-b", "main", bare)
        if scaffold:
            # What a hub that scaffolds new repos pushes before the client
            # has pushed anything
            work = str(tmp_path_factory.mktemp("hub-clone"))
            git("clone", "-q", bare, work)
            with open(os.path.join(work, ".gitignore"), "w") as f:
                f.write("env/\n")
            with open(os.path.join(work, "README.md"), "w") as f:
                f.write("# From the hub\n")
            git("add", "-A", cwd=work)
            git("commit", "-q", "-m", "Initial commit", cwd=work)
            git("push", "-q", "origin", "main", cwd=work)
        return bare

    posted: list[dict] = []
    remote = {"url": ""}

    posted_resp: dict = {}

    def post(path, json=None, **kwargs):
        posted.append(json)
        return {"git_repo_url": remote["url"]} | posted_resp

    existing: set[str] = set()
    on_hub: dict[str, dict] = {}
    # What looking up the user raises, and whether each lookup could log in
    user_error: dict[str, Exception | None] = {"error": None}
    login_allowed: list[bool] = []

    def get(path, params=None, allow_login=True, **kwargs):
        if path == "/user":
            login_allowed.append(allow_login)
            if user_error["error"] is not None:
                raise user_error["error"]
            return {"github_username": "someone"}
        if path == "/projects":
            found = on_hub.get(params["github_repo"].lower())
            return {
                "data": [found] if found else [],
                "count": int(bool(found)),
            }
        if path not in existing:
            raise RuntimeError("404: Not found")
        return {"git_repo_url": remote["url"]}

    remote_names: list[str] = []

    def configure_remote() -> str:
        remote_names.append(calkit.detect_project_name())
        return "calkit"

    monkeypatch.setattr(calkit.hub, "post", post)
    monkeypatch.setattr(calkit.hub, "get", get)
    monkeypatch.setattr(calkit.hub, "get_hub_url", lambda: "https://hub.test")
    monkeypatch.setattr(calkit.dvc, "configure_remote", configure_remote)
    monkeypatch.setattr(
        calkit.dvc, "set_remote_auth", lambda remote_name: None
    )
    for scaffold in [True, False]:
        # A project with history of its own and nowhere to push it
        project = str(tmp_path_factory.mktemp("project"))
        os.chdir(project)
        git("init", "-q", "-b", "main")
        subprocess.check_call(["dvc", "init", "-q"])
        with open("calkit.yaml", "w") as f:
            f.write("name: my-project\ntitle: My project\n")
        git("add", "-A")
        git("commit", "-q", "-m", "Start")
        remote["url"] = make_remote(scaffold=scaffold)
        result = runner.invoke(update_app, ["hub", "--create-repo"])
        assert result.exit_code == 0, result.output
        # The hub is asked not to scaffold, since there's history to push
        assert posted[-1]["empty_repo"] is True
        # Whatever the hub did, the first push goes through without force
        git("push", "-q", "origin", "main")
        assert git("rev-parse", "HEAD") == git(
            "rev-parse", "main", cwd=remote["url"]
        )
        log = git("log", "--format=%s")
        assert ("Join the hub's initial commits" in log) is scaffold
        # None of the hub's files are taken, and the README is ours
        assert not os.path.exists(".gitignore")
        with open("README.md") as f:
            assert f.read().startswith("# My project")
        ck_info = calkit.load_calkit_info()
        assert ck_info["hub"] == "https://hub.test"
        assert ck_info["git_repo_url"] == remote["url"]
        assert ck_info["owner"] == "someone"
        assert git("status", "--porcelain") == ""
    # A project already on the hub, e.g., created there for this repo, is
    # connected to without asking the hub to create it again
    existing.add("/projects/someone/my-project")
    n_posted = len(posted)
    git("remote", "set-url", "origin", remote["url"])
    # Nor is anything pushed to it meanwhile, e.g., by a collaborator,
    # dropped from the history, where a push would be refused instead
    other = str(tmp_path_factory.mktemp("other"))
    git("clone", "-q", remote["url"], other)
    git("commit", "-q", "--allow-empty", "-m", "Meanwhile", cwd=other)
    git("push", "-q", "origin", "main", cwd=other)
    with open("calkit.yaml", "w") as f:
        f.write("name: my-project\ntitle: My project\n")
    git("commit", "-q", "-am", "Disconnect")
    result = runner.invoke(update_app, ["hub", "https://hub.test"])
    assert result.exit_code == 0, result.output
    assert "already exists" in result.output
    assert len(posted) == n_posted
    assert calkit.load_calkit_info()["hub"] == "https://hub.test"
    assert "Meanwhile" not in git("log", "--format=%s")
    # An org's repo already on the hub is found by its URL, and the remote
    # is named for the account that owns it there, which is lowercase
    on_hub["acme-lab/widget"] = {
        "owner_account_name": "acme-lab",
        "name": "widget",
    }
    # A remote not named 'origin' is used if it's the only one
    git("remote", "rename", "origin", "github")
    git("remote", "set-url", "github", "git@github.com:Acme-Lab/widget.git")
    with open("calkit.yaml", "w") as f:
        f.write("title: Widget\n")
    result = runner.invoke(
        update_app, ["hub", "https://hub.test", "--no-commit"]
    )
    assert result.exit_code == 0, result.output
    assert len(posted) == n_posted
    assert remote_names[-1] == "acme-lab/widget"
    ck_info = calkit.load_calkit_info()
    assert ck_info["owner"] == "acme-lab"
    assert ck_info["name"] == "widget"
    assert "https://hub.test/acme-lab/widget" in result.output
    # One the client creates takes the owner the hub gave it
    on_hub.clear()
    with open("calkit.yaml", "w") as f:
        f.write("name: widget\ntitle: Widget\n")
    posted_resp["owner_account_name"] = "acme-lab"
    result = runner.invoke(
        update_app, ["hub", "https://hub.test", "--no-commit"]
    )
    assert result.exit_code == 0, result.output
    assert posted[-1]["git_repo_url"] == "https://github.com/Acme-Lab/widget"
    assert remote_names[-1] == "acme-lab/widget"
    assert calkit.load_calkit_info()["owner"] == "acme-lab"
    # Someone not logged in is offered the login, then connected, but the
    # lookup never logs in on its own, so declining is possible
    import calkit.core

    def run_device_flow():
        user_error["error"] = None
        return "token"

    monkeypatch.setattr(calkit.hub, "run_device_flow", run_device_flow)
    for answer, tty, no_login, error in [
        ("n\n", True, False, ValueError("No token")),
        ("", False, False, ValueError("No token")),
        ("", True, True, ValueError("No token")),
        ("", True, False, RuntimeError("503: Unavailable")),
        ("y\n", True, False, ValueError("No token")),
    ]:
        monkeypatch.setattr(calkit.core, "is_tty", lambda tty=tty: tty)
        if no_login:
            monkeypatch.setenv("CALKIT_NO_INTERACTIVE_LOGIN", "1")
        else:
            monkeypatch.delenv("CALKIT_NO_INTERACTIVE_LOGIN", raising=False)
        user_error["error"] = error
        on_hub.clear()
        with open("calkit.yaml", "w") as f:
            f.write("name: widget\ntitle: Widget\n")
        result = runner.invoke(
            update_app,
            ["hub", "https://hub.test", "--no-commit"],
            input=answer,
        )
        asked = "Log in now?" in result.output
        if answer == "y\n":
            assert result.exit_code == 0, result.output
            assert user_error["error"] is None
            assert calkit.load_calkit_info()["owner"] == "acme-lab"
        elif isinstance(error, RuntimeError):
            # Logging in can't fix a hub that's down
            assert result.exit_code != 0
            assert "Failed to reach" in result.output
            assert not asked
        else:
            # Declining, or with no way to ask, says how to log in
            assert result.exit_code != 0
            assert "calkit hub login" in result.output
            assert asked == (tty and not no_login)
    assert login_allowed and not any(login_allowed)


def test_update_env_lock(tmp_dir, monkeypatch):
    import calkit.environments as envs
    import calkit.workspace

    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {
        "bench": {"kind": "system", "lock": ["os", "cpu-count"]},
        "far": {
            "kind": "system",
            "host": "bigbox.invalid",
            "wdir": "/work",
            "lock": ["os", "cpu-count"],
        },
        "plain": {"kind": "system"},
        "pick": {
            "kind": "switch",
            "switch": [{"use": "plain"}],
            "lock": ["os"],
        },
        "py": {
            "kind": "uv-venv",
            "path": "requirements.txt",
            "prefix": ".venv",
        },
        "job": {"kind": "slurm", "host": "cluster.invalid"},
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    env = ck_info["environments"]["bench"]
    lock_fpath = os.path.join(".calkit", "env-locks", "bench", "info.json")
    result = runner.invoke(update_app, ["env", "-n", "bench", "--lock"])
    assert result.exit_code == 0
    locked = envs.read_system_env_lock(env_name="bench", env=env)
    assert locked == envs.get_system_lock_data(["os", "cpu-count"])
    # Running it again changes nothing, and says so
    result = runner.invoke(update_app, ["env", "-n", "bench", "--lock"])
    assert result.exit_code == 0
    assert "already locked" in result.output
    # A lock from another machine is replaced, and the change reported
    with open(lock_fpath, "w") as f:
        json.dump({"os": "SomeOtherOS", "cpu-count": 1}, f)
    result = runner.invoke(update_app, ["env", "-n", "bench", "--lock"])
    assert result.exit_code == 0
    assert "SomeOtherOS" in result.output
    assert envs.read_system_env_lock(
        env_name="bench", env=env
    ) == envs.get_system_lock_data(["os", "cpu-count"])
    # Any other kind is rebuilt from its spec, taking the newest versions it
    # allows rather than the ones its lock pins
    with open("requirements.txt", "w") as f:
        f.write("six\n")
    py_env = ck_info["environments"]["py"]
    py_lock_fpath = envs.get_env_lock_fpath(
        env=py_env, env_name="py", as_posix=False
    )
    assert py_lock_fpath is not None
    os.makedirs(os.path.dirname(py_lock_fpath), exist_ok=True)
    with open(py_lock_fpath, "w") as f:
        f.write("six==1.15.0\n")
    result = runner.invoke(update_app, ["env", "-n", "py", "--lock"])
    assert result.exit_code == 0, result.output
    with open(py_lock_fpath) as f:
        relocked = f.read()
    assert "six==" in relocked
    assert "six==1.15.0" not in relocked
    # A scheduler env is locked to its config, so there's nothing to redo
    result = runner.invoke(update_app, ["env", "-n", "job", "--lock"])
    assert result.exit_code == 0, result.output
    assert "nothing to relock" in result.output
    # A remote env is locked to the far end, not this machine
    monkeypatch.setattr(
        calkit.workspace,
        "remote_system_info",
        lambda ws, apps=None: {"os": "FarOS", "cpu_count": 128},
    )
    result = runner.invoke(update_app, ["env", "-n", "far", "--lock"])
    assert result.exit_code == 0, result.output
    assert "bigbox.invalid" in result.output
    assert envs.read_system_env_lock(
        env_name="far", env=ck_info["environments"]["far"]
    ) == {"os": "FarOS", "cpu-count": 128}
    # A switch is locked to the machine its pick runs on
    result = runner.invoke(update_app, ["env", "-n", "pick", "--lock"])
    assert result.exit_code == 0, result.output
    with open(os.path.join(".calkit", "env-locks", "pick", "info.json")) as f:
        assert json.load(f) == envs.get_system_lock_data(["os"])
    # Nothing to relock without machine properties or a machine
    result = runner.invoke(update_app, ["env", "-n", "plain", "--lock"])
    assert result.exit_code != 0
    result = runner.invoke(update_app, ["env", "-n", "nope", "--lock"])
    assert result.exit_code != 0
    result = runner.invoke(
        update_app, ["env", "-n", "bench", "--lock", "--add", "numpy"]
    )
    assert result.exit_code != 0
    assert "not both" in result.output
    # An unreadable lock doesn't stop a relock
    with open(lock_fpath, "w") as f:
        f.write("{not json")
    result = runner.invoke(update_app, ["env", "-n", "bench", "--lock"])
    assert result.exit_code == 0
    assert envs.read_system_env_lock(
        env_name="bench", env=env
    ) == envs.get_system_lock_data(["os", "cpu-count"])


def test_update_path_storage(tmp_dir, tmp_path_factory):
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], text=True)

    def update(*args: str):
        return runner.invoke(update_app, ["path-storage", *args])

    def last_commit() -> tuple[str, list[str]]:
        out = git("show", "--pretty=%s", "--name-only", "--no-renames")
        subject, *paths = [line for line in out.splitlines() if line]
        return subject, sorted(paths)

    def outputs() -> list:
        stage = calkit.load_calkit_info()["pipeline"]["stages"]["make"]
        return list(stage["outputs"])

    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"] = {
        "stages": {
            "make": {
                "kind": "shell-command",
                "environment": "_system",
                "command": "echo hi > out.txt && echo yo > other.txt",
                "outputs": [
                    {"path": "out.txt", "storage": "git"},
                    "other.txt",
                ],
            },
            "paper": {
                "kind": "latex",
                "environment": "_system",
                "target_path": "paper/main.tex",
            },
            "sub": {
                "kind": "shell-command",
                "environment": "_system",
                "wdir": "sub",
                "command": "echo s > out.txt",
                "outputs": [{"path": "out.txt", "storage": "git"}],
            },
            "zipped": {
                "kind": "shell-command",
                "environment": "_system",
                "command": "echo z > z.txt",
                "outputs": [{"path": "z.txt", "storage": "dvc-zip"}],
            },
            "figs": {
                "kind": "shell-command",
                "environment": "_system",
                "command": "mkdir -p figs && echo f > figs/a.txt",
                "outputs": ["figs"],
            },
        }
    }
    calkit.save_calkit_info(ck_info)
    os.makedirs("paper")
    os.makedirs("sub")
    for path in ["paper/main.tex", "paper/main.pdf", "z.txt", "notes.txt"]:
        with open(path, "w") as f:
            f.write("x")
    with open("data.csv", "w") as f:
        f.write("a,b\n")
    subprocess.check_call(["calkit", "add", "--to", "dvc", "data.csv"])
    subprocess.check_call(["calkit", "run", "make", "sub", "figs"])
    git("add", "-A")
    git("commit", "-qm", "Set up")
    # Nothing that isn't here, only Git or DVC, and nothing zipped yet
    assert update("missing.txt", "--to", "dvc").exit_code != 0
    assert update("out.txt", "--to", "s3").exit_code != 0
    result = update("z.txt", "--to", "git")
    assert result.exit_code != 0
    assert "zipped" in result.output
    # Nor part of something DVC tracks as a whole, which would leave it in
    # both
    result = update("figs/a.txt", "--to", "git")
    assert result.exit_code != 0
    assert "overlaps" in result.output
    assert not git("ls-files", "--", "figs").strip()
    # A Git-stored output moves to DVC without its stage rerunning, and its
    # storage goes back to the default rather than being spelled out
    shutil.copy("out.txt", "my copy.txt")
    git("add", "my copy.txt")
    result = update("out.txt", "--to", "dvc")
    assert result.exit_code == 0, result.output
    assert outputs() == ["out.txt", "other.txt"]
    assert not git("ls-files", "--", "out.txt").strip()
    assert git("check-ignore", "out.txt").strip() == "out.txt"
    assert "up to date" in subprocess.check_output(
        ["dvc", "status", "make"], text=True
    )
    # What it changed is committed, including the ignore rule, but nothing
    # else that's staged, even a copy Git would call a rename
    assert last_commit() == (
        "Move out.txt to DVC",
        [".gitignore", "calkit.yaml", "dvc.yaml", "out.txt"],
    )
    assert git("status", "--porcelain").splitlines() == ['A  "my copy.txt"']
    git("commit", "-qm", "Copy")
    # A stage's outputs are relative to its working directory
    result = update("sub/out.txt", "--to", "dvc")
    assert result.exit_code == 0, result.output
    stage = calkit.load_calkit_info()["pipeline"]["stages"]["sub"]
    assert list(stage["outputs"]) == ["out.txt"]
    assert not git("ls-files", "--", "sub/out.txt").strip()
    assert last_commit()[0] == "Move sub/out.txt to DVC"
    assert not git("status", "--porcelain").strip()
    # Back to Git, with outputs and a file added on its own, which leaves
    # none of them ignored or still tracked by DVC
    result = update("out.txt", "other.txt", "data.csv", "--to", "git")
    assert result.exit_code == 0, result.output
    assert [o["storage"] for o in outputs()] == ["git", "git"]
    for path in ["out.txt", "other.txt", "data.csv"]:
        assert git("ls-files", "--", path).strip() == path
    assert not os.path.isfile("data.csv.dvc")
    subject, committed = last_commit()
    assert subject == "Move 3 paths to Git"
    assert {"out.txt", "other.txt", "data.csv", "data.csv.dvc"} <= set(
        committed
    )
    assert not git("status", "--porcelain").strip()
    # And the file on its own back to DVC
    result = update("data.csv", "--to", "dvc")
    assert result.exit_code == 0, result.output
    assert os.path.isfile("data.csv.dvc")
    assert not git("ls-files", "--", "data.csv").strip()
    assert last_commit() == (
        "Move data.csv to DVC",
        [".gitignore", "data.csv", "data.csv.dvc"],
    )
    # A file tracked by both is repaired rather than skipped
    git("add", "-f", "data.csv")
    git("commit", "-qm", "Track it twice")
    result = update("data.csv", "--to", "dvc")
    assert result.exit_code == 0, result.output
    assert not git("ls-files", "--", "data.csv").strip()
    assert last_commit() == ("Move data.csv to DVC", ["data.csv"])
    # Which leaves nothing to commit the next time
    result = update("data.csv", "--to", "dvc")
    assert result.exit_code == 0, result.output
    assert "No changes to commit" in result.output
    # A .gitignore with changes of its own isn't staged, since that would
    # commit them too, and when DVC's autostage, which 'calkit add' turned
    # on, stages it anyway, that's said
    with open(".gitignore", "a") as f:
        f.write("# Mine\n")
    result = update("notes.txt", "--to", "dvc")
    assert result.exit_code == 0, result.output
    assert "check them before committing" in result.output
    assert "/notes.txt" in open(".gitignore").read()
    assert last_commit() == (
        "Move notes.txt to DVC",
        ["notes.txt", "notes.txt.dvc"],
    )
    assert "# Mine" not in git("show", "HEAD:.gitignore")
    git("commit", "-qam", "Ignore")
    # Left staged if asked, or during a merge, which a commit would end
    head = git("rev-parse", "HEAD")
    result = update("out.txt", "--to", "dvc", "--no-commit")
    assert result.exit_code == 0, result.output
    assert "Commit calkit.yaml and dvc.yaml" in result.output
    assert git("rev-parse", "HEAD") == head
    assert "D  out.txt" in git("status", "--porcelain").splitlines()
    git("commit", "-qam", "To DVC by hand")
    git("checkout", "-qb", "other")
    git("commit", "-q", "--allow-empty", "-m", "Other")
    git("checkout", "-q", "-")
    git("merge", "-q", "--no-ff", "--no-commit", "other")
    head = git("rev-parse", "HEAD")
    result = update("data.csv", "--to", "git")
    assert result.exit_code == 0, result.output
    assert "merge is in progress" in result.output
    assert git("rev-parse", "HEAD") == head
    git("commit", "-qm", "Merge other")
    # A path a stage's kind implies, here a LaTeX PDF, is set where that
    # stage declares it; recording it in DVC is refused while the stage is
    # out of date, since that would pass it off as current
    result = update("paper/main.pdf", "--to", "git")
    assert result.exit_code == 0, result.output
    stage = calkit.load_calkit_info()["pipeline"]["stages"]["paper"]
    assert stage["pdf_storage"] == "git"
    result = update("paper/main.pdf", "--to", "dvc")
    assert result.exit_code != 0
    assert "out of date" in result.output
    # A cell output's storage is set on the cell output
    with open("nb.ipynb", "w") as f:
        json.dump(
            {
                "cells": [],
                "metadata": {},
                "nbformat": 4,
                "nbformat_minor": 5,
            },
            f,
        )
    with open("cell.png", "wb") as f:
        f.write(b"png")
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {
        "py": {"kind": "uv-venv", "path": "requirements.txt", "python": "3.12"}
    }
    ck_info["pipeline"]["stages"]["nb"] = {
        "kind": "jupyter-notebook",
        "notebook_path": "nb.ipynb",
        "environment": "py",
        "cell_outputs": [
            {"kind": "figure", "output_path": "cell.png", "cell_id": "a"}
        ],
    }
    calkit.save_calkit_info(ck_info)
    result = update("cell.png", "--to", "git")
    assert result.exit_code == 0, result.output
    stage = calkit.load_calkit_info()["pipeline"]["stages"]["nb"]
    assert stage["cell_outputs"][0]["storage"] == "git"
    assert git("ls-files", "--", "cell.png").strip() == "cell.png"
    # A project in a subdirectory of its repo, where Git runs from above it
    os.chdir(tmp_path_factory.mktemp("parent"))
    git("init", "-q")
    os.makedirs("proj")
    subprocess.check_call(["calkit", "-C", "proj", "init"])
    os.chdir("proj")
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"] = {
        "stages": {
            "make": {
                "kind": "shell-command",
                "environment": "_system",
                "command": "echo hi > out.txt",
                "outputs": [{"path": "out.txt", "storage": "git"}],
            }
        }
    }
    calkit.save_calkit_info(ck_info)
    with open("notes.txt", "w") as f:
        f.write("x")
    subprocess.check_call(["calkit", "run"])
    git("add", "-A")
    git("commit", "-qm", "Set up")
    with open("../top.txt", "w") as f:
        f.write("x")
    git("add", "../top.txt")
    result = update("out.txt", "notes.txt", "--to", "dvc")
    assert result.exit_code == 0, result.output
    subject, committed = last_commit()
    assert subject == "Move 2 paths to DVC"
    assert {"proj/out.txt", "proj/notes.txt.dvc", "proj/.gitignore"} <= set(
        committed
    )
    assert git("diff", "--staged", "--name-only").split() == ["top.txt"]
    assert not git("ls-files", "--", "out.txt", "notes.txt").strip()
    assert git("ls-files", "--", "notes.txt.dvc").strip() == "notes.txt.dvc"
    result = update("out.txt", "notes.txt", "--to", "git")
    assert result.exit_code == 0, result.output
    assert git("ls-files", "--", "out.txt", "notes.txt").split() == [
        "notes.txt",
        "out.txt",
    ]


def test_update_comment(tmp_dir):
    def ck(*args: str) -> str:
        return subprocess.run(
            ["calkit", *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    os.makedirs("paper")
    with open("paper/main.tex", "w") as f:
        f.write("\\input{intro}\n\nA paragraph.\n")
    with open("paper/intro.tex", "w") as f:
        f.write("% COMMENT id=aaaa0001\n%   A:\n%     Why?\nIntro text.\n")
    with open("note.md", "w") as f:
        f.write("<!-- COMMENT id=bbbb0002\n  B:\n    Hm.\n-->\nSome text.\n")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "paper": {
                            "kind": "latex",
                            "target_path": "main.tex",
                            "wdir": "paper",
                            "environment": "_system",
                        },
                        "note": {
                            "kind": "markdown",
                            "target_path": "note.md",
                            "pdf": {"environment": "_system"},
                        },
                    }
                }
            },
            f,
        )

    def thread(id_: str) -> dict:
        listed = json.loads(ck("list", "comments", "--json"))
        return next(c for c in listed if c["id"] == id_)

    # An ID finds its thread in any of the project's documents, including
    # what they input, to reply and resolve at once
    assert (
        ck(
            "update",
            "comment",
            "--id",
            "aaaa0001",
            "-r",
            "Because.",
            "--resolve",
            "--author",
            "C",
        )
        == "aaaa0001"
    )
    t = thread("aaaa0001")
    assert t["resolved"]
    assert [m["text"] for m in t["messages"]] == ["Why?", "Because."]
    # A line needs its file, and a thread without an ID gets one
    ck("update", "comment", "paper/intro.tex", "-l", "1", "--reopen")
    assert not thread("aaaa0001")["resolved"]
    with open("note.md", "w") as f:
        f.write("<!-- COMMENT\n  B:\n    Hm.\n-->\nSome text.\n")
    new_id = ck("update", "comment", "note.md", "-l", "2", "--resolve")
    with open("note.md") as f:
        assert f.read().startswith(f"<!-- COMMENT id={new_id} resolved=true\n")
    for args in [
        ["update", "comment", "--id", "nope", "--resolve"],
        ["update", "comment", "-l", "1", "--resolve"],
        ["update", "comment", "--id", "aaaa0001"],
        ["update", "comment", "--id", "aaaa0001", "--resolve", "--reopen"],
    ]:
        res = subprocess.run(["calkit", *args], capture_output=True)
        assert res.returncode != 0, args


def test_update_question(tmp_dir):
    from datetime import date

    from calkit.models.core import ProjectInfo

    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["git", "config", "user.name", "Ada"])
    subprocess.check_call(["git", "config", "user.email", "ada@example.org"])
    calkit.save_calkit_info(
        {
            "questions": [
                "Does it work?",
                {
                    "question": "Why?",
                    "name": "why",
                    "hypothesis": "Because.",
                    "answer": "Because.",
                    "evidence": [],
                },
            ]
        }
    )
    # Nothing to do, no such question, AI disclosed with no sign-off, or a
    # sign-off with nothing to sign off on
    for args in [
        ["question", "1"],
        ["question", "3", "--notes", "x"],
        ["question", "nope", "--notes", "x"],
        ["question", "1", "--with-ai", "Claude Opus 5"],
        ["question", "1", "--verify", ""],
        ["question", "1", "--approach", "Run it.", "--validate", ""],
        ["question", "2", "--verify", ""],
    ]:
        result = runner.invoke(update_app, args)
        assert result.exit_code != 0, args
    # A plain question becomes an entry when a field is set
    result = runner.invoke(
        update_app, ["question", "1", "--approach", "Run it."]
    )
    assert result.exit_code == 0, result.output
    questions = calkit.load_calkit_info()["questions"]
    assert questions[0] == {"question": "Does it work?", "approach": "Run it."}
    # By name, a new field goes where it would be written by hand, and
    # sign-offs are recorded from Git's identity, covering this same update
    result = runner.invoke(
        update_app,
        [
            "question",
            "why",
            "--approach",
            "Ask.",
            "--verify",
            "Read the code.",
            "--validate",
            "Read the answer.",
            "--with-ai",
            "Claude Opus 5",
        ],
    )
    assert result.exit_code == 0, result.output
    q = calkit.load_calkit_info()["questions"][1]
    assert list(q) == [
        "question",
        "name",
        "hypothesis",
        "approach",
        "answer",
        "evidence",
        "verifications",
        "validations",
    ]
    ada = {"name": "Ada", "email": "ada@example.org"}
    for field, notes in [
        ("verifications", "Read the code."),
        ("validations", "Read the answer."),
    ]:
        # With the time, so signing off again the same day is a new record
        signed = q[field][0].pop("date")
        assert signed.tzinfo is not None and signed.date() == date.today()
        assert q[field] == [
            {"by": {**ada, "with_ai": "Claude Opus 5"}, "notes": notes}
        ]
    # Signing off again replaces that person's sign-off of that kind only,
    # and notes are optional
    result = runner.invoke(update_app, ["question", "2", "--validate", ""])
    assert result.exit_code == 0, result.output
    q = calkit.load_calkit_info()["questions"][1]
    assert q["validations"][0].pop("date") >= signed
    assert q["validations"] == [{"by": ada}]
    assert q["verifications"][0]["notes"] == "Read the code."
    assert ProjectInfo.model_validate(calkit.load_calkit_info())


def test_update_markdown(tmp_dir):
    def run(*args):
        return subprocess.run(
            ["calkit", "update", "markdown", *args],
            capture_output=True,
            text=True,
        )

    subprocess.run(["git", "init", "-q"], check=True)
    with open("calkit.yaml", "w") as f:
        f.write("name: blog\n")
    os.makedirs("_posts")
    os.makedirs("_data")
    with open("_data/r.json", "w") as f:
        json.dump({"summary": {"frac": 0.6}, "n": 15}, f)
    post = (
        "Only <!-- ckvalue _data/r.json summary.frac .0% -->?"
        "<!-- /ckvalue --> of\n"
        "<!-- ckvalue _data/r.json n -->?<!-- /ckvalue --> runs.\n"
    )
    with open("_posts/a.md", "w") as f:
        f.write(post)
    with open("_posts/b.md", "w") as f:
        f.write("No values here.\n")
    # With no files named and no markdown stages, there's nothing to do
    res = run()
    assert res.returncode != 0
    assert "none are declared as markdown stages" in res.stdout + res.stderr
    # Checking reports what's stale without writing it
    res = run("--check", "_posts/a.md", "_posts/b.md")
    assert res.returncode != 0
    assert "Values in _posts/a.md are out of date" in res.stdout
    with open("_posts/a.md") as f:
        assert f.read() == post
    # Updating writes only the file that shows values
    res = run("_posts/a.md", "_posts/b.md")
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.strip() == "Updated values in _posts/a.md"
    with open("_posts/a.md") as f:
        text = f.read()
    assert "-->60%<!-- /ckvalue -->" in text
    assert "n -->15<!-- /ckvalue -->" in text
    assert run("--check", "_posts/a.md").returncode == 0
    # A block that isn't ended fails with what to add, and a bracketed
    # format, as LaTeX's \\ckvalue takes one, is moved after the key
    with open("_posts/old.md", "w") as f:
        f.write(
            "<!-- calkit values path=_data/r.json -->\n\n"
            "N is <!-- calkit value key=n -->15<!-- /calkit value -->.\n"
        )
    res = run("_posts/old.md")
    assert res.returncode != 0
    assert "_posts/old.md:1" in res.stdout + res.stderr
    assert "add '<!-- /calkit values -->'" in res.stdout + res.stderr
    with open("_posts/old.md", "w") as f:
        f.write(
            "N is <!-- ckvalue[.1f] _data/r.json n -->15<!-- /ckvalue -->\n"
        )
    assert run("--check", "_posts/old.md").returncode != 0
    res = run("_posts/old.md")
    assert res.returncode == 0, res.stdout + res.stderr
    with open("_posts/old.md") as f:
        assert f.read() == (
            "N is <!-- ckvalue _data/r.json n .1f -->15.0<!-- /ckvalue -->\n"
        )
    # What a file includes is kept current, and checked, the same way
    with open("_posts/inc.md", "w") as f:
        f.write(
            "<!-- calkit include path=_posts/a.md -->\n"
            "<!-- /calkit include -->\n"
        )
    res = run("--check", "_posts/inc.md")
    assert res.returncode != 0
    assert "Included text in _posts/inc.md is out of date" in res.stdout
    res = run("_posts/inc.md")
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.strip() == "Updated included text in _posts/inc.md"
    with open("_posts/inc.md") as f:
        assert "-->60%<!-- /ckvalue -->" in f.read()
    assert run("--check", "_posts/inc.md").returncode == 0
    # A markdown stage's file is updated with no files named
    with open("calkit.yaml", "w") as f:
        f.write(
            "name: blog\npipeline:\n  stages:\n    post:\n"
            "      kind: markdown\n      target_path: _posts/a.md\n"
        )
    with open("_data/r.json", "w") as f:
        json.dump({"summary": {"frac": 0.8}, "n": 15}, f)
    res = run()
    assert res.returncode == 0, res.stdout + res.stderr
    with open("_posts/a.md") as f:
        assert "-->80%<!-- /ckvalue -->" in f.read()
    # A key the results file doesn't have is reported with its line
    with open("_posts/a.md", "a") as f:
        f.write("<!-- ckvalue _data/r.json missing -->?<!-- /ckvalue -->\n")
    res = run("_posts/a.md")
    assert res.returncode != 0
    assert "_posts/a.md:3" in res.stdout + res.stderr
    assert "no key 'missing'" in res.stdout + res.stderr
    # Images are checked against their imports, whether written from the
    # project root, as a website serves them, or relative to the file.
    # Ones that weren't imported, or that only appear in code, are not.
    os.makedirs("images/p")
    for name in ["a.png", "b.png", "photo.jpg"]:
        with open(f"images/p/{name}", "w") as f:
            f.write(name)
    ck_info = calkit.load_calkit_info()
    ck_info["figures"] = [
        {"path": f"images/p/{name}", "imported_from": {"project": "o/p"}}
        for name in ["a.png", "b.png"]
    ]
    calkit.save_calkit_info(ck_info)
    for name in ["a.png", "b.png"]:
        path = f"images/p/{name}"
        calkit.provenance.write_import_lock(
            path, {"hash": calkit.provenance.hash_path(path)}
        )
    with open("_posts/c.md", "w") as f:
        f.write(
            "![A](/images/p/a.png)\n![B](../images/p/b.png)\n"
            "![Photo](/images/p/photo.jpg)\n`![C](/images/p/c.png)`\n"
        )
    res = run("--check", "_posts/c.md")
    assert res.returncode == 0, res.stdout + res.stderr
    with open("images/p/a.png", "a") as f:
        f.write("edited")
    os.remove("images/p/b.png")
    res = run("_posts/c.md")
    out = res.stdout + res.stderr
    # Reported, but nothing to update, so not a failure unless checking
    assert res.returncode == 0, out
    assert "images/p/a.png, which has been edited since it was imported" in (
        out
    )
    assert "images/p/b.png, imported from o/p, which does not exist" in out
    assert "photo.jpg" not in out
    assert "c.png" not in out
    res = run("--check", "_posts/c.md")
    assert res.returncode != 0
    assert "2 imported image(s) don't match their imports" in (
        res.stdout + res.stderr
    )


def test_update_license(tmp_dir):
    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["git", "config", "user.name", "Some Person"])
    subprocess.check_call(["git", "config", "user.email", "sp@example.org"])
    # The copyright holder defaults to Git's user.name
    subprocess.check_call(["calkit", "update", "license"])
    with open("LICENSE") as f:
        assert f"Copyright (c) {calkit.utcnow().year} Some Person" in (
            f.read()
        )
    # An explicit one wins
    subprocess.check_call(
        ["calkit", "update", "license", "-c", "Other Person"]
    )
    with open("LICENSE") as f:
        assert f"Copyright (c) {calkit.utcnow().year} Other Person" in (
            f.read()
        )
    # With neither set, the command says what to pass
    subprocess.check_call(["git", "config", "user.name", ""])
    res = subprocess.run(
        ["calkit", "update", "license"], capture_output=True, text=True
    )
    assert res.returncode != 0
    assert "--copyright-holder" in res.stderr


def test_update_hub_in_a_repo_folder(tmp_dir, monkeypatch):
    import calkit.dvc
    import calkit.hub

    def git(*args, cwd="."):
        return subprocess.check_output(["git", *args], cwd=cwd, text=True)

    posted: list[dict] = []
    on_hub: list[dict] = []
    taken: set[str] = set()

    def post(path, json=None, **kwargs):
        posted.append(json)
        if json["name"] in taken:
            raise RuntimeError(f"409: Name '{json['name']}' is already used")
        return {"owner_account_name": "someone", "name": json["name"]}

    def get(path, params=None, allow_login=True, **kwargs):
        if path == "/user":
            return {"github_username": "someone"}
        if path == "/projects":
            return {"data": list(on_hub), "count": len(on_hub)}
        raise RuntimeError("404: Not found")

    def get_late(path, params=None, allow_login=True, **kwargs):
        if path == "/projects" and lookups_left[0] == 0:
            lookups_left[0] += 1
            return {"data": [], "count": 0}
        return get(path, params=params, allow_login=allow_login, **kwargs)

    def post_occupied(path, json=None, **kwargs):
        posted.append(json)
        raise RuntimeError(f"409: A project already exists at '{folder}'")

    monkeypatch.setattr(calkit.hub, "post", post)
    monkeypatch.setattr(calkit.hub, "get", get)
    monkeypatch.setattr(calkit.hub, "get_hub_url", lambda: "https://hub.test")
    monkeypatch.setattr(calkit.dvc, "configure_remote", lambda: "calkit")
    monkeypatch.setattr(
        calkit.dvc, "set_remote_auth", lambda remote_name: None
    )
    top = os.getcwd()
    git("init", "-q", "-b", "main")
    git("config", "user.email", "test@test.com")
    git("config", "user.name", "Test")
    with open("calkit.yaml", "w") as f:
        f.write("name: root\ntitle: Root\n")
    folder = os.path.join("examples", "demo")
    os.makedirs(os.path.join(folder, ".dvc"))
    with open(os.path.join(folder, ".dvc", "config"), "w") as f:
        f.write("")
    with open(os.path.join(folder, "calkit.yaml"), "w") as f:
        f.write("name: demo\ntitle: Demo\n")
    git("add", "-A")
    git("commit", "-q", "-m", "Start")
    os.chdir(folder)
    # A folder of a repo with no remote isn't offered a repo of its own
    result = runner.invoke(update_app, ["hub", "https://hub.test"])
    assert result.exit_code != 0
    assert "add one to the repo" in result.output
    assert posted == []
    # With one, the hub adopts it, and is told which folder the project is
    # in, even though the repo's root project is already there
    git("remote", "add", "origin", "git@github.com:someone/mono.git")
    mono = "https://github.com/someone/mono"
    on_hub.append(
        {"owner_account_name": "someone", "name": "root", "git_repo_url": mono}
    )
    result = runner.invoke(update_app, ["hub", "https://hub.test"])
    assert result.exit_code == 0, result.output
    assert posted[-1]["path"] == "examples/demo"
    assert posted[-1]["git_repo_exists"] is True
    assert posted[-1]["git_repo_url"] == "https://github.com/someone/mono"
    # What's committed is this folder's, not the repo root's
    assert git("status", "--porcelain", cwd=top) == ""
    committed = git("show", "--name-only", "--format=", "HEAD").split()
    assert "examples/demo/calkit.yaml" in committed
    assert "calkit.yaml" not in committed
    assert calkit.load_calkit_info()["hub"] == "https://hub.test"
    with open(os.path.join(top, "calkit.yaml")) as f:
        assert f.read() == "name: root\ntitle: Root\n"
    # Once the folder's project is on the hub it's connected to, not made
    on_hub.append(
        {
            "owner_account_name": "someone",
            "name": "demo",
            # As the hub has it, whatever the separator here
            "path": "examples/demo",
            "git_repo_url": mono,
        }
    )
    with open("calkit.yaml", "w") as f:
        f.write("name: demo\ntitle: Demo\n")
    n_posted = len(posted)
    result = runner.invoke(update_app, ["hub", "https://hub.test"])
    assert result.exit_code == 0, result.output
    assert "already exists" in result.output
    assert len(posted) == n_posted
    # The repo root is still the root, with no path sent
    os.chdir(top)
    on_hub.clear()
    result = runner.invoke(
        update_app, ["hub", "https://hub.test", "--no-commit"]
    )
    assert result.exit_code == 0, result.output
    assert "path" not in posted[-1]
    # A name its owner already uses elsewhere is another project's, so
    # connecting fails rather than sharing that project's storage
    os.chdir(folder)
    taken.add("demo")
    result = runner.invoke(update_app, ["hub", "https://hub.test"])
    assert result.exit_code != 0
    assert "is another project" in result.output
    # Listed as a subproject of the repo's root, it's on the hub with that
    taken.clear()
    with open(os.path.join(top, "calkit.yaml"), "a") as f:
        f.write("subprojects:\n  - path: examples/demo\n")
    n_posted = len(posted)
    result = runner.invoke(update_app, ["hub", "https://hub.test"])
    assert result.exit_code != 0
    assert "subproject" in result.output
    assert len(posted) == n_posted
    # Unless the hub has it as a project of its own, e.g., one made before
    # subprojects were nested, which it's connected to
    on_hub.append(
        {
            "owner_account_name": "someone",
            "name": "demo",
            "path": "examples/demo",
            "git_repo_url": mono,
        }
    )
    result = runner.invoke(update_app, ["hub", "https://hub.test"])
    assert result.exit_code == 0, result.output
    assert len(posted) == n_posted
    # A folder the hub has a project for, e.g., one a push just added, which
    # the first lookup missed, is connected to once creating it says so
    with open(os.path.join(top, "calkit.yaml"), "w") as f:
        f.write("name: root\ntitle: Root\n")
    lookups_left = [0]
    monkeypatch.setattr(calkit.hub, "get", get_late)
    monkeypatch.setattr(calkit.hub, "post", post_occupied)
    result = runner.invoke(update_app, ["hub", "https://hub.test"])
    assert result.exit_code == 0, result.output
    assert "already exists" in result.output
    assert calkit.load_calkit_info()["name"] == "demo"


def test_update_release_github_draft(
    kit_project, monkeypatch, httpserver, tmp_path
):
    import calkit.kits
    from calkit.cli.main import app

    def get_requests(method: str) -> list:
        return [req for req, _ in httpserver.log if req.method == method]

    def get_remote_refs() -> str:
        return subprocess.check_output(
            ["git", "ls-remote", remote_dir], text=True
        )

    def get_head_sha() -> str:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True
        ).strip()

    def draft(*args: str):
        return runner.invoke(
            app, ["new", "release", "--to", "github", "--draft", *args]
        )

    def publish(*args: str):
        return runner.invoke(app, ["update", "release", "--publish", *args])

    def publish_drafts(*args: str):
        return runner.invoke(
            app, ["update", "release", "--publish-drafts", *args]
        )

    def get_listed() -> dict:
        res = runner.invoke(app, ["list", "releases", "--json"])
        assert res.exit_code == 0, res.stdout
        return json.loads(res.stdout)

    # A local repo stands in for the one on GitHub
    remote_dir = str(tmp_path / "remote.git")
    github_url = "https://github.com/test-owner/test-project"
    for cmd in [
        ["git", "init", "-q", "--bare", remote_dir],
        ["git", "remote", "set-url", "origin", github_url],
        ["git", "config", f"url.{remote_dir}.insteadOf", github_url],
    ]:
        subprocess.check_call(cmd)
    monkeypatch.setenv(
        "CALKIT_GITHUB_API_URL", httpserver.url_for("").rstrip("/")
    )
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setattr(
        calkit.releases, "check_project_release_archive", lambda *a, **k: None
    )
    releases_path = "/repos/test-owner/test-project/releases"
    httpserver.expect_request(releases_path, method="POST").respond_with_json(
        {
            "id": 7,
            "upload_url": httpserver.url_for("/upload") + "{?name,label}",
        }
    )
    httpserver.expect_request(
        f"{releases_path}/7", method="PATCH"
    ).respond_with_json({"html_url": f"{github_url}/releases/tag/some-tag"})
    httpserver.expect_request(
        f"{releases_path}/7", method="DELETE"
    ).respond_with_data("", status=204)
    httpserver.expect_request("/upload", method="POST").respond_with_json(
        {"state": "uploaded"}, status=201
    )
    # A draft is only a record, committed here, with nothing on GitHub and
    # no commit of its own, since it's published from whichever merges it
    res = draft(
        "-n",
        "review/1",
        "--description",
        "For review.",
        "figures/fig.pdf",
        "scripts/make.py",
    )
    assert res.exit_code == 0, res.stdout
    assert "calkit update release -n review/1 --publish" in res.stdout
    assert not httpserver.log
    repo = git.Repo()
    assert not repo.tags
    assert not repo.is_dirty()
    assert repo.head.commit.message.strip() == "Draft release review/1"
    assert get_remote_refs() == ""
    release = calkit.load_calkit_info()["releases"]["review/1"]
    assert release["publisher"] == "github"
    assert release["path"] == ["figures/fig.pdf", "scripts/make.py"]
    assert release["draft"] is True
    assert release["git_rev"] is None
    assert release["url"] is None
    assert get_listed()["review/1"]["published"] is False
    # What it holds can't have changes that aren't committed
    branch = repo.active_branch.name
    subprocess.check_call(["git", "push", "-q", "origin", branch])
    with open("scripts/make.py") as f:
        make_py = f.read()
    with open("scripts/make.py", "w") as f:
        f.write(make_py + "\n# Not committed\n")
    res = publish("-n", "review/1")
    assert res.exit_code != 0
    assert "Uncommitted changes" in res.stdout + res.stderr
    assert not httpserver.log
    with open("scripts/make.py", "w") as f:
        f.write(make_py)
    # Once its record is merged, publishing fetches what's missing, tags
    # that commit, and sends the files, then records where it went in a
    # commit after the one tagged
    fetched = []
    fetch_missing_paths = calkit.releases.fetch_missing_paths
    monkeypatch.setattr(
        calkit.releases,
        "fetch_missing_paths",
        lambda *args: fetched.append(args) or fetch_missing_paths(*args),
    )
    head_sha = get_head_sha()
    res = publish("-n", "review/1")
    assert res.exit_code == 0, res.stdout
    assert fetched[0][0] == ["figures/fig.pdf", "scripts/make.py"]
    created, *uploads = get_requests("POST")
    assert created.json["tag_name"] == "review/1"
    assert created.json["name"] == "review/1"
    assert created.json["body"] == "For review."
    assert [req.args["name"] for req in uploads] == ["fig.pdf", "make.py"]
    with open("figures/fig.pdf", "rb") as f:
        assert uploads[0].data == f.read()
    patched = get_requests("PATCH")[0].json
    assert patched == {"draft": False, "make_latest": "false"}
    assert f"{head_sha}\trefs/tags/review/1^{{}}" in get_remote_refs()
    repo = git.Repo()
    assert not repo.is_dirty()
    assert repo.head.commit.message.strip() == "Publish release review/1"
    assert repo.head.commit.parents[0].hexsha == head_sha
    assert f"{get_head_sha()}\trefs/heads/{branch}" in get_remote_refs()
    release = calkit.load_calkit_info()["releases"]["review/1"]
    assert release["draft"] is False
    assert release["git_rev"] == head_sha
    assert release["url"] == f"{github_url}/releases/tag/some-tag"
    assert get_listed()["review/1"]["published"] is True
    # It's published once, which its record says without asking the remote
    httpserver.clear_log()
    res = publish("-n", "review/1")
    assert res.exit_code != 0
    assert "already published" in res.stdout + res.stderr
    assert not httpserver.log
    # A record with nothing saying it's published isn't a draft, e.g., one
    # brought in from GitHub, whose tag may not be on the remote
    ck_info = calkit.load_calkit_info()
    ck_info["releases"]["imported"] = {
        "kind": "project",
        "path": ".",
        "publisher": "github",
    }
    calkit.save_calkit_info(ck_info)
    subprocess.check_call(["git", "commit", "-qam", "Import release"])
    assert calkit.releases.get_github_draft_names(ck_info) == []
    assert get_listed()["imported"]["published"] is True
    res = publish("-n", "imported")
    assert res.exit_code != 0
    assert "already published" in res.stdout + res.stderr
    # Every draft can be published at once, e.g., by a workflow that runs
    # when they're merged, each as it was drafted, and one that can't be
    # doesn't keep the rest from it
    assert draft("-n", "v1", "--no-github-latest", ".").exit_code == 0
    res = draft("-n", "v2", "--kit", "--github-latest", "figures/fig.png")
    assert res.exit_code == 0, res.stdout
    ck_info = calkit.load_calkit_info()
    assert ck_info["releases"]["v1"]["github_latest"] is False
    assert ck_info["releases"]["v2"]["github_latest"] is True
    ck_info["releases"]["gone"] = ck_info["releases"]["v2"] | {
        "path": "figures/gone.png"
    }
    ck_info["releases"] = {
        name: ck_info["releases"][name]
        for name in ["review/1", "imported", "gone", "v1", "v2"]
    }
    calkit.save_calkit_info(ck_info)
    subprocess.check_call(["git", "commit", "-qam", "Draft another"])
    subprocess.check_call(["git", "push", "-q", "origin", branch])
    for args in [["-n", "v1"], ["--publish"], ["--github-latest"]]:
        res = publish_drafts(*args)
        assert res.exit_code != 0
    res = publish_drafts()
    assert res.exit_code != 0
    assert "Couldn't publish: gone" in res.stdout + res.stderr
    created = [r for r in get_requests("POST") if r.path == releases_path]
    assert [r.json["name"] for r in created] == ["Kit test v1", "v2"]
    latest = [r.json["make_latest"] for r in get_requests("PATCH")]
    assert latest == ["false", "true"]
    uploads = [r for r in get_requests("POST") if r.path == "/upload"]
    assert [r.args["name"] for r in uploads] == ["kit-test-v1.zip", "fig.png"]
    with open(tmp_path / "fig.png", "wb") as f:
        f.write(uploads[1].data)
    assert calkit.kits.read(str(tmp_path / "fig.png")) is not None
    for name in ["v1", "v2"]:
        assert f"refs/tags/{name}" in get_remote_refs()
    assert "refs/tags/imported" not in get_remote_refs()
    assert f"{get_head_sha()}\trefs/heads/{branch}" in get_remote_refs()
    assert calkit.releases.get_github_draft_names(
        calkit.load_calkit_info()
    ) == ["gone"]
    res = runner.invoke(app, ["delete", "release", "gone"])
    assert res.exit_code == 0, res.stdout
    httpserver.clear_log()
    res = publish_drafts()
    assert res.exit_code == 0, res.stdout
    assert "No draft releases" in res.stdout
    assert not httpserver.log
    # A draft is checked again when it's published, since what it releases
    # can change before then
    for name in ["v3", "v4"]:
        assert draft("-n", name, "figures/fig.pdf").exit_code == 0
    with open("scripts/make.py", "a") as f:
        f.write("\n# Changed\n")
    subprocess.check_call(["git", "commit", "-qam", "Change script"])
    res = publish("-n", "v3")
    assert res.exit_code != 0
    assert "not up-to-date" in res.stdout + res.stderr
    assert not httpserver.log
    assert "refs/tags/v3" not in get_remote_refs()
    assert "v3" not in [t.name for t in git.Repo().tags]
    # One whose tag is on the remote was published without its record
    # saying so, e.g., where the branch couldn't be pushed to, so it's
    # recorded and not published again, as it is in a clone without tags
    subprocess.check_call(["git", "tag", "-a", "v3", "-m", "Release v3"])
    v3_sha = get_head_sha()
    subprocess.check_call(["git", "push", "-q", "origin", "refs/tags/v3"])
    subprocess.check_call(["git", "tag", "-d", "v3"])
    httpserver.expect_oneshot_request(
        f"{releases_path}/tags/v3", method="GET"
    ).respond_with_json({"message": "Not Found"}, status=404)
    res = publish("-n", "v3")
    assert res.exit_code != 0
    assert "no release published for it" in res.stdout + res.stderr
    assert calkit.load_calkit_info()["releases"]["v3"]["draft"] is True
    httpserver.expect_request(
        f"{releases_path}/tags/v3", method="GET"
    ).respond_with_json({"html_url": f"{github_url}/releases/tag/v3"})
    httpserver.clear_log()
    res = publish("-n", "v3")
    assert res.exit_code == 0, res.stdout
    assert not get_requests("POST")
    release = calkit.load_calkit_info()["releases"]["v3"]
    assert release["draft"] is False
    assert release["git_rev"] == v3_sha
    assert release["url"] == f"{github_url}/releases/tag/v3"
    assert not git.Repo().is_dirty()
    # Only a draft can be deleted
    res = runner.invoke(app, ["delete", "release", "v1"])
    assert res.exit_code != 0
    assert "published on GitHub" in res.stdout + res.stderr
    res = runner.invoke(app, ["delete", "release", "v4"])
    assert res.exit_code == 0, res.stdout
    assert set(calkit.load_calkit_info()["releases"]) == {
        "review/1",
        "imported",
        "v1",
        "v2",
        "v3",
    }


def test_update_stage_mark_repro(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    repo = git.Repo()
    repo.git.config("user.name", "Ada Lovelace")
    repo.git.config("user.email", "ada@example.com")
    # A project whose results were made by hand, before it had a pipeline
    os.makedirs("raw")
    for case in ["a", "b"]:
        with open(f"raw/{case}.txt", "w") as f:
            f.write(f"{case} by hand\n")
    with open("config.txt", "w") as f:
        f.write("tilt = 6\n")
    ck_info = {
        "pipeline": {
            "stages": {
                "sim": {
                    "kind": "shell-command",
                    "command": "echo {case} rerun > raw/{case}.txt",
                    "environment": "_system",
                    "iterate_over": [
                        {"arg_name": "case", "values": ["a", "b", "c"]}
                    ],
                    "inputs": ["config.txt"],
                    "outputs": [{"path": "raw/{case}.txt", "storage": None}],
                },
                "plot": {
                    "kind": "shell-command",
                    "command": "cat raw/a.txt raw/b.txt > plot.txt",
                    "environment": "_system",
                    "inputs": ["raw/a.txt", "raw/b.txt"],
                    "outputs": [{"path": "plot.txt", "storage": "git"}],
                },
                "always": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "_system",
                    "always_run": True,
                },
            }
        }
    }

    def write_ck_info() -> None:
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump(ck_info, f)

    def mark(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["calkit", "update", "stage", *args],
            capture_output=True,
            text=True,
        )

    def get_stale() -> list[str]:
        return calkit.pipeline.get_status().stale_stage_names

    write_ck_info()
    # Someone has to say why, for a stage that's there and can be vouched for
    assert "Say why" in mark("sim", "--mark-repro", " ").stderr
    for name, message in [
        ("nope", "Stage 'nope' not found"),
        ("sim@nope", "has no item 'nope'"),
        ("sim@c", "vouch for from sim@c; missing raw/c.txt"),
        ("always", "always runs"),
    ]:
        res = mark(name, "--mark-repro", "Because.")
        assert res.returncode != 0
        assert message in res.stderr
    assert calkit.read_stage_runs() == {}
    # Items with outputs are marked, without running or changing them, and
    # the one that was never made is left out of date
    res = mark("sim", "--mark-repro", "Made by hand with this config.")
    assert res.returncode == 0, res.stderr
    assert "Marked 'sim@a' up to date, never run here" in res.stdout
    assert "Left 'sim@c' as it was" in res.stdout + res.stderr
    with open("raw/a.txt") as f:
        assert f.read() == "a by hand\n"
    assert get_stale() == ["sim@c", "plot"]
    run = calkit.read_stage_runs()["sim@a"]
    assert run["attestation"]["by"] == {
        "name": "Ada Lovelace",
        "email": "ada@example.com",
    }
    assert run["attestation"]["notes"] == "Made by hand with this config."
    assert run["attestation"]["overrode"] == {"never_run": True}
    assert "last_run" not in run and "start_time" not in run
    # The rest runs as usual, leaving those alone
    subprocess.check_call(["calkit", "run"])
    with open("plot.txt") as f:
        assert f.read() == "a by hand\nb by hand\n"
    assert get_stale() == []
    assert "already up to date" in mark("sim", "--mark-repro", "Again.").stderr
    # Whose word results rest on can be seen later
    check = ["calkit", "check", "stage-runs"]
    out = subprocess.check_output(check, text=True)
    assert "Stage 'sim@a': Marked up to date without being run" in out
    assert "by Ada Lovelace on" in out
    assert "Made by hand with this config." in out
    assert "sim@c" not in out and "besides 2 marked" in out
    described = subprocess.check_output(
        ["calkit", "describe", "file", "raw/a.txt"], text=True
    )
    assert "by Ada Lovelace" in described
    # A change that matters is still caught
    with open("config.txt", "w") as f:
        f.write("tilt = 0\n")
    assert get_stale() == ["sim@a", "sim@b", "sim@c"]
    # and one that doesn't can be marked, saying what was overridden and
    # what run made the outputs
    c_run = calkit.read_stage_runs()["sim@c"]
    res = mark("sim@c", "--mark-repro", "It doesn't read the tilt.")
    assert "despite changes to config.txt" in res.stdout
    assert get_stale() == ["sim@a", "sim@b"]
    run = calkit.read_stage_runs()["sim@c"]
    assert run["attestation"]["overrode"] == {
        "modified_inputs": ["config.txt"]
    }
    assert run["last_run"] == c_run
    # Marked again, it's still the run that made them
    ck_info["pipeline"]["stages"]["sim"]["command"] = (
        "echo {case}  rerun > raw/{case}.txt"
    )
    write_ck_info()
    res = mark("sim@c", "--mark-repro", "Only whitespace.")
    assert "despite changes to its command" in res.stdout
    assert calkit.read_stage_runs()["sim@c"]["last_run"] == c_run
    # Running one replaces its attestation, but a current one isn't run
    subprocess.check_call(["calkit", "run"])
    assert get_stale() == []
    runs = calkit.read_stage_runs()
    assert "attestation" not in runs["sim@a"]
    assert "attestation" in runs["sim@c"]
    subprocess.check_call(["calkit", "run", "--force"])
    assert not any(
        "attestation" in run for run in calkit.read_stage_runs().values()
    )
    out = subprocess.check_output(check, text=True)
    assert out.strip() == "Every stage in dvc.lock matches its recorded run"
    # One committed to dvc.lock without a word is caught, and can be given
    # one
    with open("plot.txt", "w") as f:
        f.write("edited\n")
    subprocess.check_call(["dvc", "commit", "-f", "-q", "plot"])
    assert subprocess.run(check).returncode != 0
    res = mark("plot", "--mark-repro", "Fixed a typo.")
    assert res.returncode == 0, res.stderr
    subprocess.check_call(check)
    # A missing input can't be vouched for
    os.remove("config.txt")
    res = mark("sim", "--mark-repro", "Because.")
    assert "sim@a is missing config.txt" in res.stderr
    # Several can be marked at once, but only marked
    with open("config.txt", "w") as f:
        f.write("tilt = 1\n")
    with open("plot.txt", "w") as f:
        f.write("edited again\n")
    res = mark("sim@a", "plot", "--mark-repro", "Both fine.")
    assert "Marked 'sim@a'" in res.stdout and "Marked 'plot'" in res.stdout
    assert get_stale() == ["sim@b", "sim@c"]
    res = mark("sim", "plot", "--add-input", "x.txt")
    assert "Only --mark-repro" in res.stderr


def test_update_stage_mark_repro_notebook(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    nb = nbformat.v4.new_notebook(
        cells=[
            nbformat.v4.new_code_cell(
                "print(1)",
                execution_count=1,
                outputs=[nbformat.v4.new_output("stream", text="1\n")],
            ),
            nbformat.v4.new_code_cell("print(2)"),
            nbformat.v4.new_code_cell(""),
        ]
    )
    nbformat.write(nb, "plot.ipynb")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "plot": {
                            "kind": "jupyter-notebook",
                            "notebook_path": "plot.ipynb",
                            "environment": "_system",
                        }
                    }
                }
            },
            f,
        )
    cmd = ["calkit", "update", "stage", "plot", "--mark-repro", "Ran it."]
    executed = ".calkit/notebooks/executed/plot.ipynb"
    html = ".calkit/notebooks/html/plot.html"

    def set_run(counts: list[int | None], text: str) -> None:
        for cell, count in zip(nb.cells, counts):
            cell.execution_count = count
        nb.cells[0].outputs = [nbformat.v4.new_output("stream", text=text)]
        nbformat.write(nb, "plot.ipynb")

    def mark() -> subprocess.CompletedProcess:
        return subprocess.run(cmd, capture_output=True, text=True)

    # One with cells that weren't run, were run out of order, or failed
    # can't stand in for a run
    for counts, error in [
        ([1, None], False),
        ([9, 3], False),
        ([1, 3], False),
        ([1, 2], True),
    ]:
        set_run(counts, "1\n")
        if error:
            nb.cells[1].outputs = [
                nbformat.v4.new_output("error", ename="E", evalue="")
            ]
            nbformat.write(nb, "plot.ipynb")
        res = mark()
        assert res.returncode == 1
        assert f"missing {executed}" in res.stderr
        assert not os.path.exists(executed)
    nb.cells[1].outputs = []
    # One run in Jupyter can, so the copies a run would save come from it
    set_run([1, 2], "1\n")
    res = mark()
    assert res.returncode == 0, res.stderr
    assert nbformat.read(executed, 4).cells[0].outputs[0].text == "1\n"
    assert os.path.isfile(html)
    assert not calkit.pipeline.get_status().stale_stages
    # A change to its code that shows the same is copied too
    nb.cells[0].source = "print( 1 )"
    set_run([1, 2], "1\n")
    assert mark().returncode == 0
    assert nbformat.read(executed, 4).cells[0].source == "print( 1 )"
    # If they show something else, either could be newer, e.g., if a run's
    # changes to the notebook were discarded, so it's up to whoever knows
    nb.cells[0].source = "print(222)"
    set_run([3, 4], "222\n")
    res = mark()
    assert res.returncode == 1
    assert "either could be newer" in res.stderr
    assert nbformat.read(executed, 4).cells[0].outputs[0].text == "1\n"
    os.remove(executed)
    assert f"may not be the ones in {html}" in mark().stderr
    os.remove(html)
    assert mark().returncode == 0
    assert nbformat.read(executed, 4).cells[0].outputs[0].text == "222\n"
    with open(html, encoding="utf-8") as f:
        assert "222" in f.read()
    # but one whose outputs were cleared keeps them, like any other output
    nb.cells[0].source = "print( 222 )"
    nb.cells[0].outputs = []
    nb.cells[0].execution_count = None
    nbformat.write(nb, "plot.ipynb")
    assert mark().returncode == 0
    assert nbformat.read(executed, 4).cells[0].outputs[0].text == "222\n"
    # Values saved from its cells only come from a run
    set_run([1, 2], "222\n")
    with open("calkit.yaml") as f:
        ck_info = calkit.ryaml.load(f)
    stage = ck_info["pipeline"]["stages"]["plot"]
    stage["cell_outputs"] = [
        {"kind": "value", "cell_id": nb.cells[0].id, "variable_name": "x"}
    ]
    calkit.save_calkit_info(ck_info)
    os.remove(executed)
    os.remove(html)
    assert f"missing {executed}" in mark().stderr
    # An item's notebook is its own
    del stage["cell_outputs"]
    stage["notebook_path"] = "{name}.ipynb"
    stage["iterate_over"] = [{"arg_name": "name", "values": ["plot"]}]
    calkit.save_calkit_info(ck_info)
    res = mark()
    assert "Marked 'plot@plot' up to date" in res.stdout, res.stderr
    assert nbformat.read(executed, 4).cells[0].outputs[0].text == "222\n"


def test_update_stage_mark_repro_failures(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    repo = git.Repo()

    def make_stage(name: str, **kwargs) -> dict:
        return {
            "kind": "shell-command",
            "command": f"cat in.txt > {name}.txt",
            "environment": "_system",
            "inputs": ["in.txt"],
            "outputs": [f"{name}.txt"],
        } | kwargs

    def write_stages(stages: dict, **kwargs) -> None:
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump({"pipeline": {"stages": stages}} | kwargs, f)

    def write(path: str, text: str) -> None:
        with open(path, "w") as f:
            f.write(text)

    def mark(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["calkit", "update", "stage", *args, "--mark-repro", "Fine."],
            capture_output=True,
            text=True,
        )

    def read(path: str) -> str | None:
        if not os.path.exists(path):
            return None
        with open(path) as f:
            return f.read()

    stages = {"a": make_stage("a"), "b": make_stage("b")}
    write_stages({"a": stages["a"]})
    write("in.txt", "1\n")
    subprocess.check_call(["calkit", "run"])
    # An output Git tracks though DVC stores it is handed over, as in a run
    write_stages(stages)
    write("b.txt", "by hand\n")
    repo.git.add("-f", "b.txt")
    repo.git.add("-A")
    repo.git.commit("-m", "Add results")
    write("in.txt", "2\n")
    res = mark("a", "b")
    assert res.returncode == 0, res.stderr
    assert "Stopped tracking b.txt with Git" in res.stdout + res.stderr
    assert calkit.pipeline.get_status().stale_stage_names == []
    # dvc.lock and the record of who vouched for it are staged together
    staged = repo.git.diff("--cached", "--name-only").split()
    assert {"dvc.lock", ".calkit/stage-runs.json"} <= set(staged)
    # Once discarded, the stage really runs, rather than DVC bringing back
    # what was vouched for
    repo.git.reset("--hard")
    write("in.txt", "2\n")
    subprocess.check_call(["calkit", "run", "a"])
    assert read("a.txt") == "2\n"
    # If any can't be recorded, none are
    write("in.txt", "3\n")
    before = [read("dvc.lock"), read(".calkit/stage-runs.json")]
    commit_path = calkit.dvc.commit_path

    def fail_on_b(dvc_repo, path, **kwargs):
        if path == "b":
            raise RuntimeError("disk full")
        commit_path(dvc_repo, path, **kwargs)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(calkit.dvc, "commit_path", fail_on_b)
        with pytest.raises(ValueError, match="disk full"):
            calkit.pipeline.mark_stages_reproduced(["a", "b"], {"notes": ""})
    assert [read("dvc.lock"), read(".calkit/stage-runs.json")] == before
    # including when interrupted, with what Git had staged
    repo.git.add("-f", "b.txt")
    staged = repo.git.ls_files("--stage")
    ck_yaml = read("calkit.yaml")

    def interrupt_on_b(dvc_repo, path, **kwargs):
        if path == "b":
            raise KeyboardInterrupt
        commit_path(dvc_repo, path, **kwargs)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(calkit.dvc, "commit_path", interrupt_on_b)
        with pytest.raises(KeyboardInterrupt):
            calkit.pipeline.mark_stages_reproduced(["a", "b"], {"notes": ""})
        res = runner.invoke(
            update_app,
            ["stage", "b", "--add-input", "a.txt", "--mark-repro", "Fine."],
        )
        assert res.exit_code != 0
    assert [read("dvc.lock"), read(".calkit/stage-runs.json")] == before
    assert repo.git.ls_files("--stage") == staged
    assert read("calkit.yaml") == ck_yaml
    repo.git.rm("-q", "--cached", "b.txt")
    # Nor is calkit.yaml changed
    ck_yaml = read("calkit.yaml")
    res = mark("a", "--add-input", "nope.txt")
    assert "a is missing nope.txt" in res.stderr
    assert read("calkit.yaml") == ck_yaml
    # A subproject's stage is marked from its own folder, even if this
    # project has one by the same name
    os.makedirs("sub")
    with open("sub/calkit.yaml", "w") as f:
        calkit.ryaml.dump({"pipeline": {"stages": {"a": stages["a"]}}}, f)
    write("sub/in.txt", "1\n")
    assert (
        "missing a.txt"
        in subprocess.run(
            ["calkit", "update", "stage", "a", "--mark-repro", "Fine."],
            cwd="sub",
            capture_output=True,
            text=True,
        ).stderr
    )
    write("sub/a.txt", "1\n")
    subprocess.check_call(
        ["calkit", "update", "stage", "a", "--mark-repro", "Fine."],
        cwd="sub",
    )
    assert list(calkit.read_stage_runs("sub")) == ["a"]
    shutil.rmtree("sub")
    # An empty folder is nothing to vouch for
    os.makedirs("empty")
    write_stages(stages | {"c": make_stage("c", outputs=["empty"])})
    assert "missing empty" in mark("c").stderr
    # An environment that can't be checked leaves it unknown what's current
    write("requirements.txt", "no-such-package-ck==99\n")
    write_stages(
        {"a": make_stage("a", environment="py")},
        environments={
            "py": {
                "kind": "uv-venv",
                "path": "requirements.txt",
                "prefix": ".venv",
            }
        },
    )
    assert "Failed to check environments" in mark("a").stderr


def test_update_stage_mark_repro_detected_inputs(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    repo = git.Repo()

    def write(path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def write_script(case: str, *paths: str) -> None:
        reads = " + ".join(f"open('{p}').read()" for p in paths)
        write(
            f"src/{case}.py", f"open('out/{case}.txt', 'w').write({reads})\n"
        )

    def mark(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["calkit", "update", "stage", *args, "--mark-repro", "Same."],
            capture_output=True,
            text=True,
        )

    def get_stale() -> list[str]:
        return calkit.pipeline.get_status().stale_stage_names

    def get_deps(name: str) -> list[str]:
        with open("dvc.yaml") as f:
            return calkit.ryaml.load(f)["stages"][name]["deps"]

    # It can't run here, which is when someone's word is most needed
    fit = {
        "kind": "python-script",
        "script_path": "src/{case}.py",
        "environment": "_system",
        "requirements": ["no-such-app-ck"],
        "iterate_over": [{"arg_name": "case", "values": ["a", "b"]}],
        "detect_inputs": True,
        "outputs": [{"path": "out/{case}.txt", "storage": "git"}],
    }
    write("calkit.yaml", json.dumps({"pipeline": {"stages": {"fit": fit}}}))
    for case in ["a", "b"]:
        write(f"{case}.csv", "1\n")
        write_script(case, f"{case}.csv")
        write(f"out/{case}.txt", "made elsewhere\n")
    # Items are named as they're shown
    res = mark("fit@a")
    assert res.returncode == 0, res.stderr
    assert "Marked 'fit@a' up to date, never run here" in res.stdout
    assert get_stale() == ["fit@b"]
    res = mark("fit")
    assert "'fit@a' was already up to date" in res.stdout
    assert "Marked 'fit@b' up to date" in res.stdout
    assert get_stale() == []
    assert "a.csv" in get_deps("fit[a]")
    with open("out/a.txt") as f:
        assert f.read() == "made elsewhere\n"
    # Finding their inputs did run, so that isn't on anyone's word
    runs = calkit.read_stage_runs()
    assert "attestation" not in runs["fit/detect-inputs"]
    assert "attestation" in runs["fit[a]"]
    out = subprocess.check_output(["calkit", "check", "stage-runs"], text=True)
    assert "Stage 'fit@a': Marked up to date" in out
    assert "besides 2 marked" in out
    staged = repo.git.diff("--cached", "--name-only").split()
    assert ".calkit/detected-inputs/fit/a.json" in staged
    # What a changed script now reads is part of what's vouched for
    write("new.csv", "")
    write_script("a", "a.csv", "new.csv")
    assert "fit@a" in get_stale()
    res = mark("fit@a")
    assert "despite changes to" in res.stdout and "src/a.py" in res.stdout
    assert get_stale() == []
    assert "new.csv" in get_deps("fit[a]")
    write("new.csv", "2\n")
    assert get_stale() == ["fit@a"]
    # Only the stage itself can be vouched for
    res = mark("fit/detect-inputs")
    assert res.returncode != 0 and "not found" in res.stderr
    assert "has no item 'c'" in mark("fit@c").stderr


def test_update_stage_mark_repro_made_elsewhere(tmp_dir):
    def make_stage(name: str, **kwargs) -> dict:
        return {
            "kind": "shell-command",
            "command": f"echo rerun > {name}.txt",
            "environment": "_system",
            "outputs": [f"{name}.txt"],
        } | kwargs

    def write(path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", newline="\n") as f:
            f.write(text)

    def mark(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["calkit", "update", "stage", *args, "--mark-repro", "Same."],
            capture_output=True,
            text=True,
        )

    def get_stale() -> list[str]:
        return calkit.pipeline.get_status().stale_stage_names

    subprocess.check_call(["calkit", "init"])
    write("requirements.txt", "")
    write(
        "doc.md", "```sh calkit stage name=fit outputs=[doc.txt]\ntrue\n```\n"
    )
    stages = {
        # On a cluster, before its jobs were a stage's
        "job": make_stage("job", environment="cluster"),
        # It can't run here, though its environment can be made
        "gpu": make_stage(
            "gpu",
            environment="py",
            requirements=["no-such-app-ck"],
            kind="python-script",
            script_path="gpu.py",
        ),
        "doc": {"kind": "markdown", "target_path": "doc.md"},
        "zipped": make_stage(
            "zipped", outputs=[{"path": "zipped", "storage": "dvc-zip"}]
        ),
        "data": make_stage("data", inputs=["data"]),
        "two": make_stage("two", outputs=["two.txt", "extra.txt"]),
    }
    del stages["gpu"]["command"]
    ck_info = {
        "environments": {
            "cluster": {"kind": "slurm", "host": "localhost"},
            "py": {
                "kind": "uv-venv",
                "path": "requirements.txt",
                "prefix": ".venv",
            },
        },
        "pipeline": {"stages": stages},
    }
    calkit.save_calkit_info(ck_info)
    write("gpu.py", "")
    for name in ["job", "gpu", "zipped/a", "data", "two", "extra"]:
        write(f"{name}.txt", "made elsewhere\n")
    res = mark("job", "gpu", "zipped")
    assert res.returncode == 0, res.stderr
    for name in ["job", "gpu", "zipped"]:
        assert f"Marked '{name}' up to date" in res.stdout
        assert name not in get_stale()
    with open(".calkit/scheduler/logs/job.out") as f:
        assert "marked up to date rather than run" in f.read()
    # What's pushed has what was vouched for
    write("zipped/a.txt", "again\n")
    assert mark("zipped").returncode == 0
    zip_path = calkit.dvc.zip.get_zip_path_map()["zipped"]
    with zipfile.ZipFile(zip_path) as z:
        texts = [z.read(n) for n in z.namelist() if n.endswith("a.txt")]
    assert texts == [b"again\n"]
    # A change to the environment of one that can't run here is recorded
    write("requirements.txt", "six\n")
    write("gpu.py", "# The same\n")
    res = mark("gpu")
    assert res.returncode == 0, res.stderr
    assert ".calkit/env-locks/py" in res.stdout
    # A stage a document declares
    write("doc.txt", "by hand\n")
    res = mark("doc/fit")
    assert "Marked 'doc/fit' up to date" in res.stdout, res.stderr
    # A folder without something DVC tracks in it isn't all there
    write("data/x.csv", "1\n")
    subprocess.check_call(["dvc", "add", "-q", "data/x.csv"])
    os.remove("data/x.csv")
    assert "data is missing data/x.csv" in mark("data").stderr
    # With nothing to mark, other changes are still kept
    assert mark("two").returncode == 0
    res = mark("two", "--rm-output", "extra.txt")
    assert res.returncode == 0, res.stderr
    assert "'two' was already up to date" in res.stdout
    stage = calkit.load_calkit_info()["pipeline"]["stages"]["two"]
    assert stage["outputs"] == ["two.txt"]


def test_update_stage_mark_repro_history(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    with open("in.txt", "w") as f:
        f.write("1\n")

    def write_spec(spec: str) -> None:
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump(
                {
                    "pipeline": {
                        "stages": {
                            "a": {
                                "kind": "shell-command",
                                "command": "cat in.txt > a.txt",
                                "environment": "_system",
                                "requirements": [f"git{spec}"],
                                "inputs": ["in.txt"],
                                "outputs": ["a.txt"],
                            }
                        }
                    }
                },
                f,
            )

    def mark(reason: str) -> dict:
        subprocess.check_call(
            ["calkit", "update", "stage", "a", "--mark-repro", reason]
        )
        return calkit.read_stage_runs()["a"]

    write_spec(">=2")
    subprocess.check_call(["calkit", "run"])
    real_run = calkit.read_stage_runs()["a"]
    # A change committed to dvc.lock without a word is noted, and the run
    # before it kept
    with open("in.txt", "w") as f:
        f.write("2\n")
    subprocess.check_call(["dvc", "commit", "-f", "-q", "a"])
    run = mark("First.")
    assert run["attestation"]["overrode"] == {"unrecorded_changes": True}
    assert run["last_run"] == real_run
    # Each mark since the stage last ran is kept, with what it overrode
    with open("a.txt", "w") as f:
        f.write("edited\n")
    mark("Second.")
    with open("in.txt", "w") as f:
        f.write("3\n")
    run = mark("Third.")
    assert run["attestation"]["overrode"] == {"modified_inputs": ["in.txt"]}
    earlier = run["earlier_attestations"]
    assert [a["notes"] for a in earlier] == ["First.", "Second."]
    assert earlier[1]["overrode"] == {"modified_outputs": ["a.txt"]}
    assert run["last_run"] == real_run
    assert "(marked 3 times" in calkit.pipeline.describe_attestation(run)
    # A requirement its last run doesn't meet still puts it out of date,
    # until that's vouched for too
    assert calkit.pipeline.get_status().stale_stages == {}
    write_spec(">=99")
    assert "a" in calkit.pipeline.get_status().stale_stages
    run = mark("Same output with any Git.")
    assert run["attestation"]["overrode"]["unmet_requirements"]
    assert calkit.pipeline.get_status().stale_stages == {}
    write_spec(">=100")
    assert "a" in calkit.pipeline.get_status().stale_stages
    # Running it starts over
    write_spec(">=2")
    subprocess.check_call(["calkit", "run", "--force"])
    assert "earlier_attestations" not in calkit.read_stage_runs()["a"]
    # Undoing what it was marked after leaves what the run made
    with open("in.txt", "w") as f:
        f.write("4\n")
    mark("Not that input.")
    with open("in.txt", "w") as f:
        f.write("3\n")
    subprocess.check_call(["calkit", "run"])
    with open("a.txt") as f:
        assert f.read() == "3\n"
    out = subprocess.check_output(["calkit", "check", "stage-runs"], text=True)
    assert "besides" not in out


def test_sign_off_prompts_for_email(tmp_dir, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = git.Repo.init()

    def get_email() -> str:
        return repo.git.config("--get", "user.email", with_exceptions=False)

    with open("a.txt", "w") as f:
        f.write("By hand\n")
    calkit.save_calkit_info(
        {
            "questions": [
                {"question": "Why?", "approach": "Ask.", "answer": "Because."}
            ],
            "pipeline": {
                "stages": {
                    "a": {
                        "kind": "shell-command",
                        "command": "echo rerun > a.txt",
                        "environment": "_system",
                        "outputs": [{"path": "a.txt", "storage": "git"}],
                    }
                }
            },
        }
    )
    subprocess.check_call(["calkit", "dvc", "init"])
    with open("calkit.yaml") as f:
        before = f.read()
    mark = ["stage", "a", "--mark-repro", "Fine."]
    sign = ["question", "1", "--verify", "Read it.", "--validate", "So did I."]
    # With nobody there to ask, it says how to set one
    monkeypatch.setattr(calkit.core, "is_tty", lambda: False)
    for args in [mark, sign]:
        res = runner.invoke(update_app, args, input="ada@example.com\n")
        assert res.exit_code == 1
        assert "git config user.email" in res.output
    # Declining to give one records nothing
    monkeypatch.setattr(calkit.core, "is_tty", lambda: True)
    for args in [mark, sign]:
        res = runner.invoke(update_app, args, input="")
        assert res.exit_code == 1
        assert "Enter your email" in res.output
    with open("calkit.yaml") as f:
        assert f.read() == before
    assert calkit.read_stage_runs() == {}
    assert get_email() == ""
    # It's asked for until it looks like one, then kept for next time, so
    # two sign-offs only ask once
    res = runner.invoke(update_app, sign, input="ada\nada@example.com\n")
    assert res.exit_code == 0, res.output
    assert res.output.count("Enter your email") == 2
    assert get_email() == "ada@example.com"
    q = calkit.load_calkit_info()["questions"][0]
    for field in ["verifications", "validations"]:
        assert q[field][0]["by"] == {"email": "ada@example.com"}
    repo.git.config("--unset", "user.email")
    res = runner.invoke(update_app, mark, input="bob@example.com\n")
    assert res.exit_code == 0, res.output
    attestation = calkit.read_stage_runs()["a"]["attestation"]
    assert attestation["by"] == {"email": "bob@example.com"}
    assert get_email() == "bob@example.com"
    res = runner.invoke(update_app, mark)
    assert "Enter your email" not in res.output

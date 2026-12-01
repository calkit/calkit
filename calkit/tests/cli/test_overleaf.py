"""Tests for the Overleaf CLI commands."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import git
import pytest
import typer
from typer.testing import CliRunner

import calkit
import calkit.environments.texlive
from calkit.cli.overleaf import (
    _extract_title_from_tex,
    _get_overleaf_auth,
    _get_pulled_overleaf_repo,
    overleaf_app,
)
from calkit.git import ls_files

runner = CliRunner()


def test_overleaf_status_alias_st_resolves():
    result = runner.invoke(overleaf_app, ["st"])
    assert result.exit_code == 1
    assert "No Overleaf sync info found" in result.output


def _make_temp_overleaf_project(project_id: str) -> git.Repo:
    """Creates an Overleaf project Git repo that can be imported.

    Returns the directory of the project so it can be used as an import URL.
    """
    d = calkit.overleaf.get_git_remote_url(
        project_id=project_id, token="doesnt matter"
    )
    os.makedirs(d, exist_ok=True)
    repo = git.Repo.init(path=d)
    with open(os.path.join(d, "main.tex"), "w") as f:
        f.write("This is the initial text")
    repo.git.add("main.tex")
    repo.git.commit(["-m", "Initial commit"])
    return repo


def test_overleaf(tmp_dir):
    def get_overleaf_tree(repo: git.Repo) -> set[str]:
        """List files tracked at the Overleaf repo's HEAD (post-push)."""
        out = repo.git.ls_tree("-r", "--name-only", "HEAD")
        return set(out.split("\n")) - {""}

    # First, create a temporary repo to represent the Overleaf project
    pid = str(uuid.uuid4())
    ol_repo = _make_temp_overleaf_project(pid)
    ol_repo.git.config(["receive.denyCurrentBranch", "ignore"])
    subprocess.run(["calkit", "init"], check=True)
    repo = git.Repo()
    tmp_remote = (
        Path(tempfile.gettempdir()) / "overleaf-sync-remotes" / pid
    ).as_posix()
    os.makedirs(tmp_remote, exist_ok=True)
    remote_repo = git.Repo.init(path=tmp_remote, bare=True)
    remote_repo.git.config(["receive.denyCurrentBranch", "ignore"])
    repo.git.remote(["add", "origin", tmp_remote])
    ol_url = calkit.overleaf.get_git_remote_url(pid, "no token")
    assert os.environ["CALKIT_ENV"] == "test"
    assert os.environ["CALKIT_TEST_OVERLEAF_TOKEN"] == "none"
    config = calkit.config.read()
    assert config.overleaf_token == "none"
    subprocess.run(
        [
            "calkit",
            "overleaf",
            "import",
            ol_url,
            "ol-project",
            "--title",
            "My cool Overleaf project",
        ],
        check=True,
    )
    with open("ol-project/main.tex") as f:
        txt = f.read()
        assert "This is the initial text" in txt
    # Check the TeX environment and pipeline was created properly
    ck_info = calkit.load_calkit_info()
    env = ck_info["environments"]["tex"]
    assert env == calkit.environments.texlive.DEFAULT_ENVIRONMENT
    stage = ck_info["pipeline"]["stages"]["build-ol-project"]
    assert stage["kind"] == "latex"
    assert stage["environment"] == "tex"
    assert stage["target_path"] == "ol-project/main.tex"
    # Test that we can sync
    subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale", "--no-build"],
        check=True,
    )
    # Test that we can properly resolve a merge conflict
    with open(os.path.join(ol_repo.working_dir, "main.tex"), "a") as f:
        f.write("\nHere's another line from Overleaf")
    ol_repo.git.commit(["main.tex", "-m", "Update on Overleaf"])
    with open("ol-project/main.tex", "a") as f:
        f.write("\nHere's another line from main project")
    repo.git.commit(["ol-project/main.tex", "-m", "Local edit"])
    # Another synced folder, which resolving the conflict leaves alone
    ck_info = calkit.load_calkit_info()
    ck_info["overleaf_sync"]["other"] = {
        "url": "https://www.overleaf.com/project/other123"
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    repo.git.commit(["calkit.yaml", "-m", "Sync another folder"])
    res = subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale", "--no-build"],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert (
        "ol-project/main.tex changed on Overleaf and on this machine"
        in res.stdout + res.stderr
    )
    with open("ol-project/main.tex") as f:
        txt = f.read()
    assert ">>>>>>>" in txt
    resolve_cmd = [
        "calkit",
        "overleaf",
        "sync",
        "--allow-stale",
        "--no-build",
        "--resolve",
    ]
    # Resolving with the marks still in would send them to Overleaf
    res = subprocess.run(resolve_cmd, capture_output=True, text=True)
    assert res.returncode != 0
    assert "ol-project/main.tex still has" in res.stdout + res.stderr
    with open("ol-project/main.tex", "w") as f:
        f.write(
            "\n".join(
                line
                for line in txt.splitlines()
                if not line.startswith(("<<<<<<<", "=======", ">>>>>>>"))
            )
            + "\n"
        )
    res = subprocess.run(resolve_cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert "Syncing ol-project" in res.stdout
    assert "other" not in res.stdout
    ck_info = calkit.load_calkit_info()
    del ck_info["overleaf_sync"]["other"]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    info_fpath = calkit.overleaf.get_sync_info_fpath()
    with open(info_fpath) as f:
        private_info = json.load(f)
    del private_info["other"]
    with open(info_fpath, "w") as f:
        json.dump(private_info, f, indent=2)
    repo.git.add(["calkit.yaml", info_fpath])
    repo.git.commit(["-m", "Stop syncing the other folder"])
    # Now make another change on Overleaf but allow the sync to succeed
    with open(os.path.join(ol_repo.working_dir, "main.tex"), "a") as f:
        f.write("\nHere's another line from Overleaf")
    ol_repo.git.commit(["main.tex", "-m", "Update on Overleaf"])
    subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale", "--no-build"],
        check=True,
    )
    # Test that --no-commit pulls changes from Overleaf but does not create a
    # commit in the main repo, leaving the pulled changes staged instead
    with open(os.path.join(ol_repo.working_dir, "main.tex"), "a") as f:
        f.write("\nA line that should be pulled but not committed")
    ol_repo.git.commit(["main.tex", "-m", "Update on Overleaf"])
    head_before = repo.head.commit.hexsha
    subprocess.run(
        [
            "calkit",
            "overleaf",
            "sync",
            "--allow-stale",
            "--no-build",
            "--no-commit",
        ],
        check=True,
    )
    # No new commit should have been created
    assert repo.head.commit.hexsha == head_before
    # The change should be present locally and staged
    with open("ol-project/main.tex") as f:
        assert "A line that should be pulled but not committed" in f.read()
    assert repo.git.diff(["--staged", "ol-project/main.tex"])
    assert not repo.git.diff(["ol-project/main.tex"])
    # Commit the staged changes so the working tree is clean for the next step
    repo.git.commit(["-m", "Commit pulled Overleaf changes"])
    # Test that if we add a file on Overleaf, it syncs back to the main repo
    with open(os.path.join(ol_repo.working_dir, "ol-new.txt"), "w") as f:
        f.write("Created on Overleaf")
    ol_repo.git.add("ol-new.txt")
    ol_repo.git.commit(["-m", "Update on Overleaf"])
    subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale", "--no-build"],
        check=True,
    )
    assert "ol-project/ol-new.txt" in ls_files(repo)
    # Test that if we add a file locally, it makes it to Overleaf
    os.makedirs(os.path.join(repo.working_dir, "ol-project", "figs"))
    with open(
        os.path.join(repo.working_dir, "ol-project", "figs", "fig1.txt"), "w"
    ) as f:
        f.write("Fig1 created in main repo")
    repo.git.add("ol-project/figs")
    repo.git.commit(["-m", "Add figure"])
    assert "ol-project/figs/fig1.txt" in ls_files(repo)
    subprocess.run(
        [
            "calkit",
            "overleaf",
            "sync",
            "--allow-stale",
            "--no-build",
            "--verbose",
        ],
        check=True,
    )
    # Note: We have to look at the git show in the Overleaf repo to verify the
    # file made it there, since it is a dummy remote and doesn't actually
    # update the file system
    ol_repo_git_show = ol_repo.git.show()
    print("Git show in OL repo:\n", ol_repo_git_show)
    assert "diff --git a/figs/fig1.txt b/figs/fig1.txt" in ol_repo_git_show
    assert "Fig1 created in main repo" in ol_repo_git_show
    assert "new file mode 100644" in ol_repo_git_show
    # Test that a file ignored in the main repo (and not otherwise stored) is
    # treated as ignored and does not make it to Overleaf
    with open(os.path.join(repo.working_dir, ".gitignore"), "a") as f:
        f.write("\nol-project/figs/ignored-in-main.txt\n*.pdf\n*.aux\n*.log")
    repo.git.add(".gitignore")
    repo.git.commit(["-m", "Update gitignore"])
    with open(
        os.path.join(
            repo.working_dir, "ol-project", "figs", "ignored-in-main.txt"
        ),
        "w",
    ) as f:
        f.write("This is ignored in main")
    assert repo.ignored("ol-project/figs/ignored-in-main.txt")
    subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale", "--no-build"],
        check=True,
    )
    ol_repo_git_show = ol_repo.git.show()
    print("Git show in OL repo:\n", ol_repo_git_show)
    assert "figs/ignored-in-main.txt" not in get_overleaf_tree(ol_repo)
    # Test that LaTeX aux build files and main PDFs don't make it to Overleaf
    for fname in ["main.pdf", "main.log", "main.aux"]:
        with open(
            os.path.join(repo.working_dir, "ol-project", fname), "w"
        ) as f:
            f.write("Ignored locally and shouldn't make it to Overleaf")
    subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale", "--no-build"],
        check=True,
    )
    ol_repo_git_show = ol_repo.git.show()
    print("Git show in OL repo:\n", ol_repo_git_show)
    assert "main.pdf" not in ol_repo_git_show
    assert "main.log" not in ol_repo_git_show
    assert "main.aux" not in ol_repo_git_show
    # Test that an untracked LaTeX build artifact (e.g., a .auxlock file) in
    # the synced folder is auto-ignored rather than committed during a sync,
    # and is not pushed to Overleaf
    auxlock_rel = "ol-project/out/main.auxlock"
    os.makedirs(os.path.join(repo.working_dir, "ol-project", "out"))
    with open(os.path.join(repo.working_dir, auxlock_rel), "w") as f:
        f.write("\\def \\tikzexternallocked {0}")
    subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale", "--no-build"],
        check=True,
    )
    assert auxlock_rel not in ls_files(repo)
    with open(os.path.join(repo.working_dir, ".gitignore")) as f:
        assert auxlock_rel in f.read()
    assert not repo.git.status("--porcelain", "ol-project/out")
    assert "main.auxlock" not in ol_repo.git.show()
    # Test that if we add a file locally, sync to Overleaf, then delete from
    # local, it is deleted on Overleaf as well
    with open(
        os.path.join(repo.working_dir, "ol-project", "figs", "fig2.txt"), "w"
    ) as f:
        f.write("Fig2 created in main repo")
    repo.git.add("ol-project/figs")
    repo.git.commit(["-m", "Add figure 2"])
    assert "ol-project/figs/fig2.txt" in ls_files(repo)
    subprocess.run(
        [
            "calkit",
            "overleaf",
            "sync",
            "--allow-stale",
            "--no-build",
            "--verbose",
        ],
        check=True,
    )
    ol_repo_git_show = ol_repo.git.show()
    print("Git show in OL repo:\n", ol_repo_git_show)
    assert "diff --git a/figs/fig2.txt b/figs/fig2.txt" in ol_repo_git_show
    assert "Fig2 created in main repo" in ol_repo_git_show
    assert "new file mode 100644" in ol_repo_git_show
    repo.git.rm("ol-project/figs/fig2.txt")
    repo.git.commit(["-m", "Delete figure 2"])
    subprocess.run(
        [
            "calkit",
            "overleaf",
            "sync",
            "--allow-stale",
            "--no-build",
            "--verbose",
        ],
        check=True,
    )
    assert "ol-project/figs/fig2.txt" not in ls_files(repo)
    ol_repo_git_show = ol_repo.git.show()
    print("Git show in OL repo after deletion:\n", ol_repo_git_show)
    assert "deleted file mode 100644" in ol_repo_git_show
    assert "--- a/figs/fig2.txt" in ol_repo_git_show
    # Make sure that if we add that file back on Overleaf, it comes back to the
    # main repo
    os.makedirs(os.path.join(ol_repo.working_dir, "figs"), exist_ok=True)
    with open(
        os.path.join(ol_repo.working_dir, "figs", "fig2.txt"),
        "w",
    ) as f:
        f.write("Fig2 created again on Overleaf")
    ol_repo.git.add("figs/fig2.txt")
    ol_repo.git.commit(["-m", "Add figure 2 again on Overleaf"])
    subprocess.run(
        [
            "calkit",
            "overleaf",
            "sync",
            "--allow-stale",
            "--no-build",
            "--verbose",
        ],
        check=True,
    )
    print("Overleaf Git show after adding fig2 back:", ol_repo.git.show())
    assert "ol-project/figs/fig2.txt" in ls_files(repo)
    # Test that if a file is deleted from Git but added to DVC, it is not
    # deleted from Overleaf (the file still logically exists in the DVC repo)
    with open(
        os.path.join(repo.working_dir, "ol-project", "figs", "fig3.txt"), "w"
    ) as f:
        f.write("Fig3 created in main repo")
    repo.git.add("ol-project/figs/fig3.txt")
    repo.git.commit(["-m", "Add figure 3"])
    assert "ol-project/figs/fig3.txt" in ls_files(repo)
    subprocess.run(
        [
            "calkit",
            "overleaf",
            "sync",
            "--allow-stale",
            "--no-build",
            "--verbose",
        ],
        check=True,
    )
    ol_repo_git_show = ol_repo.git.show()
    assert "diff --git a/figs/fig3.txt b/figs/fig3.txt" in ol_repo_git_show
    # Now move from Git to DVC: first remove from Git index (keeping file on
    # disk), then add to DVC so it gets moved to DVC cache
    repo.git.rm(["--cached", "ol-project/figs/fig3.txt"])
    subprocess.run(
        ["dvc", "add", "ol-project/figs/fig3.txt"],
        check=True,
        cwd=repo.working_dir,
    )
    # Commit the DVC pointer file (fig3.txt is now tracked by DVC, not Git)
    repo.git.add("ol-project/figs/fig3.txt.dvc", "ol-project/figs/.gitignore")
    repo.git.commit(["-m", "Move figure 3 from git to DVC"])
    assert "ol-project/figs/fig3.txt" not in ls_files(repo)
    # Also remove the local file to simulate the file not being pulled from
    # DVC (i.e., only the DVC pointer exists locally, not the actual file)
    fig3_path = os.path.join(
        repo.working_dir, "ol-project", "figs", "fig3.txt"
    )
    if os.path.exists(fig3_path):
        os.remove(fig3_path)
    assert not os.path.exists(fig3_path)
    subprocess.run(
        [
            "calkit",
            "overleaf",
            "sync",
            "--allow-stale",
            "--no-build",
            "--verbose",
        ],
        check=True,
    )
    ol_repo_git_show = ol_repo.git.show()
    print("Git show in OL repo after moving fig3 to DVC:\n", ol_repo_git_show)
    # The file should not have been deleted from Overleaf
    assert "deleted file mode" not in ol_repo_git_show
    assert "--- a/figs/fig3.txt" not in ol_repo_git_show


def test_overleaf_sync_paths_storage(tmp_dir):
    # Regression test for issue #922: only "stored" files (tracked by Git or
    # cached by DVC) are synced with Overleaf. DVC pipeline outputs with no
    # storage (storage: null) are treated as ignored -- never pushed, pulled,
    # or deleted from Overleaf -- whether or not they exist on disk.
    main_dir = os.path.join(str(tmp_dir), "main")
    ol_dir = os.path.join(str(tmp_dir), "ol")
    os.makedirs(os.path.join(main_dir, "pub", "aux"))
    os.makedirs(ol_dir)
    main_repo = git.Repo.init(main_dir)
    ol_repo = git.Repo.init(ol_dir)
    # Stored (git-tracked) authored files
    with open(os.path.join(main_dir, "pub", "main.tex"), "w") as f:
        f.write("Hello")
    with open(os.path.join(main_dir, "pub", "references.bib"), "w") as f:
        f.write("@article{a}")
    # A storage: null pipeline output that exists on disk (a LaTeX aux PDF):
    # must not be pushed to Overleaf
    with open(
        os.path.join(main_dir, "pub", "aux", "main-figure0.pdf"), "w"
    ) as f:
        f.write("build artifact")
    # Declare the pipeline outputs as uncached (storage: null) in dvc.yaml.
    # shared-pkg.tex is such an output that does not exist on disk locally but
    # does exist on Overleaf -- it must not be deleted from Overleaf.
    dvc_yaml = {
        "stages": {
            "build": {
                "cmd": "echo build",
                "outs": [
                    {"pub/aux": {"cache": False}},
                    {"pub/shared-pkg.tex": {"cache": False}},
                ],
            }
        }
    }
    with open(os.path.join(main_dir, "dvc.yaml"), "w") as f:
        calkit.ryaml.dump(dvc_yaml, f)
    main_repo.git.add("pub/main.tex", "pub/references.bib", "dvc.yaml")
    main_repo.git.commit(["-m", "Init project"])
    # Overleaf has the stored files plus an Overleaf-only storage: null output
    # (shared-pkg.tex) and a genuinely-removed file (deleted.tex)
    for name, content in [
        ("main.tex", "Hello"),
        ("references.bib", "@article{a, note={edited on Overleaf}}"),
        ("shared-pkg.tex", "\\usepackage{amsmath}"),
        ("deleted.tex", "removed from the project"),
    ]:
        with open(os.path.join(ol_dir, name), "w") as f:
            f.write(content)
    ol_repo.git.add(".")
    ol_repo.git.commit(["-m", "Overleaf state"])
    paths = calkit.overleaf.OverleafSyncPaths(
        main_repo=main_repo,
        overleaf_repo=ol_repo,
        path_in_project="pub",
        sync_info_for_path={},
        last_sync_commit=ol_repo.head.commit.hexsha,
    )
    # Only git-tracked authored files are "stored"
    assert paths.stored_files == {"main.tex", "references.bib"}
    # Both pipeline outputs are recognized regardless of on-disk presence
    assert "shared-pkg.tex" in paths.pipeline_output_paths
    assert "aux" in paths.pipeline_output_paths
    # The storage: null aux PDF on disk is not pushed to Overleaf
    assert set(paths.files_to_copy_to_overleaf) == {
        "main.tex",
        "references.bib",
    }
    # The Overleaf-only storage: null output is not pulled into the project
    assert "shared-pkg.tex" not in paths.files_to_copy_from_overleaf
    assert set(paths.files_to_copy_from_overleaf) == {
        "main.tex",
        "references.bib",
        "deleted.tex",
    }
    # storage: null outputs (whether on disk or only on Overleaf) and stored
    # files are preserved; only the genuinely-removed file is stale
    assert paths.stale_files_in_overleaf == ["deleted.tex"]


def test_extract_title_from_tex(tmp_dir):
    # Test that we can extract a title from a simple LaTeX file
    tex = r"""
    \documentclass{article}
    \title{My Cool Paper}
    \begin{document}
    Hello world!
    \end{document}
    """
    with open("test.tex", "w") as f:
        f.write(tex)
    title = _extract_title_from_tex("test.tex")
    assert title == "My Cool Paper"


def test_overleaf_sync_trailing_slash_or_space(tmp_dir):
    pid = str(uuid.uuid4())
    ol_repo = _make_temp_overleaf_project(pid)
    ol_repo.git.config(["receive.denyCurrentBranch", "ignore"])
    subprocess.run(["calkit", "init"], check=True)
    repo = git.Repo()
    tmp_remote = (
        Path(tempfile.gettempdir()) / "overleaf-sync-remotes" / pid
    ).as_posix()
    os.makedirs(tmp_remote, exist_ok=True)
    remote_repo = git.Repo.init(path=tmp_remote, bare=True)
    remote_repo.git.config(["receive.denyCurrentBranch", "ignore"])
    repo.git.config(["push.autoSetupRemote", "true"])
    repo.git.remote(["add", "origin", tmp_remote])
    ol_url = calkit.overleaf.get_git_remote_url(pid, "no token")
    assert os.environ["CALKIT_ENV"] == "test"
    assert os.environ["CALKIT_TEST_OVERLEAF_TOKEN"] == "none"
    config = calkit.config.read()
    assert config.overleaf_token == "none"
    subprocess.run(
        [
            "calkit",
            "overleaf",
            "import",
            ol_url,
            "pubs/applied-ocean-research",
            "--title",
            "Test Pub",
        ],
        check=True,
    )
    # Try syncing with a trailing slash
    res = subprocess.run(
        [
            "calkit",
            "overleaf",
            "sync",
            "--allow-stale",
            "pubs/applied-ocean-research/",
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"Trailing slash sync failed: {res.stderr}"
    # Try syncing with a trailing space
    res2 = subprocess.run(
        [
            "calkit",
            "overleaf",
            "sync",
            "--allow-stale",
            "pubs/applied-ocean-research ",
        ],
        capture_output=True,
        text=True,
    )
    assert res2.returncode == 0, f"Trailing space sync failed: {res2.stderr}"


def test_overleaf_link(tmp_dir):
    pid = str(uuid.uuid4())
    ol_repo = _make_temp_overleaf_project(pid)
    ol_repo.git.config(["receive.denyCurrentBranch", "ignore"])
    subprocess.run(["calkit", "init"], check=True)
    repo = git.Repo()
    tmp_remote = (
        Path(tempfile.gettempdir()) / "overleaf-sync-remotes" / pid
    ).as_posix()
    os.makedirs(tmp_remote, exist_ok=True)
    git.Repo.init(path=tmp_remote, bare=True)
    repo.git.config(["push.autoSetupRemote", "true"])
    repo.git.remote(["add", "origin", tmp_remote])
    ol_url = calkit.overleaf.get_git_remote_url(pid, "no token")
    # A paper already in the project, with no title the TeX would give
    os.makedirs("paper")
    with open(os.path.join("paper", "main.tex"), "w") as f:
        f.write("\\documentclass{article}\n\\begin{document}\nHi\n")
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"] = {
        "stages": {
            "paper": {
                "kind": "latex",
                "environment": "tex",
                "target_path": "paper/main.tex",
            }
        }
    }
    ck_info["publications"] = [
        {"path": "paper/main.pdf", "title": "A paper", "kind": "report"}
    ]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    repo.git.add("-A")
    repo.git.commit("-m", "Add paper")
    # Linking keeps the publication, fills in its stage, and pushes
    subprocess.run(["calkit", "overleaf", "link", "paper", ol_url], check=True)
    ck_info = calkit.load_calkit_info()
    assert ck_info["publications"] == [
        {
            "path": "paper/main.pdf",
            "title": "A paper",
            "kind": "report",
            "stage": "paper",
        }
    ]
    assert list(ck_info["pipeline"]["stages"]) == ["paper"]
    assert ck_info["overleaf_sync"]["paper"]["url"] == ol_url
    assert "Hi" in ol_repo.git.show("HEAD:main.tex")
    # A folder already synced is refused before anything changes
    res = subprocess.run(
        ["calkit", "overleaf", "link", "paper", ol_url],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "already synced with Overleaf" in res.stderr + res.stdout
    # Either a project to link or --new to create one, not both or neither
    for args in ([], [ol_url, "--new"]):
        res = subprocess.run(
            ["calkit", "overleaf", "link", "other", *args],
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0
        assert "or --new to create one" in res.stderr + res.stdout
    assert not os.path.exists("other")


def test_overleaf_link_root(tmp_dir):
    pid = str(uuid.uuid4())
    ol_repo = _make_temp_overleaf_project(pid)
    ol_repo.git.config(["receive.denyCurrentBranch", "ignore"])
    subprocess.run(["calkit", "init"], check=True)
    repo = git.Repo()
    tmp_remote = (
        Path(tempfile.gettempdir()) / "overleaf-sync-remotes" / pid
    ).as_posix()
    os.makedirs(tmp_remote, exist_ok=True)
    git.Repo.init(path=tmp_remote, bare=True)
    repo.git.config(["push.autoSetupRemote", "true"])
    repo.git.remote(["add", "origin", tmp_remote])
    ol_url = calkit.overleaf.get_git_remote_url(pid, "no token")
    # A document at the top of the project, beside everything else
    with open("main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\title{T}\n"
            "\\begin{document}\nRoot\n\\end{document}\n"
        )
    os.makedirs("data")
    with open("data/raw.csv", "w") as f:
        f.write("a,b\n1,2\n")
    repo.git.add("-A")
    repo.git.commit("-m", "Add paper")
    # Linking the project's own folder pushes everything saved in it
    subprocess.run(["calkit", "overleaf", "link", ".", ol_url], check=True)
    ck_info = calkit.load_calkit_info()
    assert ck_info["overleaf_sync"]["."]["url"] == ol_url
    assert list(ck_info["pipeline"]["stages"]) == ["build-main"]
    assert "Root" in ol_repo.git.show("HEAD:main.tex")
    tree = ol_repo.git.ls_tree("-r", "--name-only", "HEAD").split("\n")
    assert "data/raw.csv" in tree
    # And writing on Overleaf comes back
    ol_repo.git.reset("--hard")
    with open(os.path.join(ol_repo.working_dir, "main.tex"), "a") as f:
        f.write("% edited on Overleaf\n")
    ol_repo.git.commit("-am", "Edit")
    subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale", "--no-build"],
        check=True,
    )
    with open("main.tex") as f:
        assert "% edited on Overleaf" in f.read()


def test_get_overleaf_browser_session(monkeypatch):
    import sys
    import time
    import webbrowser

    import calkit.browser_link
    import calkit.cli.overleaf as cli
    import calkit.config

    class Config:
        overleaf_session = None

    class Client:
        def __init__(self, session):
            self.session = session

    state = {"requested": False, "opened": [], "slept": 0}
    monkeypatch.setattr(calkit.config, "read", lambda: Config())
    monkeypatch.setattr(calkit.config, "forget_secret", lambda key: None)
    monkeypatch.setattr(calkit.overleaf, "WebClient", Client)
    monkeypatch.setattr(
        cli, "_get_overleaf_session_from_hub", lambda stale=None: None
    )
    monkeypatch.setattr(calkit.browser_link, "host_installed", lambda: True)
    monkeypatch.setattr(
        calkit.browser_link, "find_extension_browsers", lambda: ["chrome"]
    )
    monkeypatch.setattr(
        calkit.browser_link, "get_default_browser", lambda: "chrome"
    )
    monkeypatch.setattr(
        calkit.browser_link,
        "request_overleaf_session",
        lambda: state.update(requested=True),
    )
    monkeypatch.setattr(
        calkit.browser_link,
        "cancel_overleaf_session_request",
        lambda: state.update(requested=False),
    )
    monkeypatch.setattr(
        calkit.browser_link,
        "overleaf_session_requested",
        lambda: state["requested"],
    )
    monkeypatch.setattr(webbrowser, "open", state["opened"].append)

    def sleep(seconds):
        # The extension hands over the browser's session on the third wait
        state["slept"] += 1
        if state["slept"] == 3:
            Config.overleaf_session = "abc"
            state["requested"] = False

    monkeypatch.setattr(time, "sleep", sleep)
    # Nothing's opened or waited for where nobody could sign in
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert cli._get_overleaf_browser_session() is None
    assert state["opened"] == []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    # Overleaf opens, and what the extension stores is returned
    assert cli._get_overleaf_browser_session() == "abc"
    assert state["opened"] == ["https://www.overleaf.com/project"]
    assert (state["slept"], state["requested"]) == (3, False)
    # One stored is used without asking, unless it's the one that's stale,
    # in which case the browser's is taken even if it's the same again
    state["slept"] = 0
    state["opened"].clear()
    assert cli._get_overleaf_browser_session() == "abc"
    assert state["opened"] == []
    assert cli._get_overleaf_browser_session(stale="abc") == "abc"
    assert state["slept"] == 3
    assert len(state["opened"]) == 1


def test_get_repo_disables_credential_store(tmp_dir):
    # Set up a repo to act as the Overleaf remote (in the test env the remote
    # URL is a local directory)
    pid = str(uuid.uuid4())
    _make_temp_overleaf_project(pid)
    dest = calkit.overleaf.get_project_dir(pid)
    # A fresh clone should reset the credential helper for that repo so only
    # the token in its remote URL is used, never a stale one from the OS
    # credential store
    repo = calkit.overleaf.clone(pid, "sometoken")
    assert os.path.isdir(os.path.join(dest, ".git"))
    assert repo.git.config(["--local", "--get", "credential.helper"]) == ""
    assert (
        repo.git.config(["--local", "--get", "credential.interactive"])
        == "false"
    )
    # Opening an already-cloned project should refresh the remote URL so an
    # updated token takes effect, and keep the credential store disabled
    repo2 = calkit.overleaf.get_repo(pid, "newtoken")
    assert repo2.git.remote(
        ["get-url", "origin"]
    ) == calkit.overleaf.get_git_remote_url(pid, "newtoken")
    assert repo2.git.config(["--local", "--get", "credential.helper"]) == ""
    # A project that has not yet been cloned should be cloned
    pid2 = str(uuid.uuid4())
    _make_temp_overleaf_project(pid2)
    calkit.overleaf.get_repo(pid2, "sometoken")
    assert os.path.isdir(
        os.path.join(calkit.overleaf.get_project_dir(pid2), ".git")
    )
    # A cache missing its .git should be re-cloned, never resolving to the
    # main project repo in a parent directory
    main_repo = git.Repo.init(".")
    # Move .git aside rather than deleting it, since Git makes its objects
    # read-only, which Windows won't delete
    os.rename(os.path.join(dest, ".git"), "moved-git")
    repo3 = calkit.overleaf.get_repo(pid, "sometoken")
    assert os.path.samefile(repo3.working_dir, dest)
    assert not main_repo.remotes


def test_overleaf_sync_paths_stage_outputs(tmp_dir):
    # Regression test for issue #979: a map-paths stage copies shared files
    # (a bibliography, a class file) into each publication's folder, so those
    # copies are gitignored pipeline outputs. They still have to reach
    # Overleaf, or the document can't compile there -- and edits made to them
    # on Overleaf must not be pulled back, since the next run overwrites them.
    # The same push-only rule covers stage outputs that are stored in Git,
    # such as a json-to-latex stage's .tex.
    main_dir = os.path.join(str(tmp_dir), "main")
    ol_dir = os.path.join(str(tmp_dir), "ol")
    os.makedirs(os.path.join(main_dir, "pubs", "shared"))
    os.makedirs(os.path.join(main_dir, "pubs", "mypub1", "figures"))
    os.makedirs(ol_dir)
    main_repo = git.Repo.init(main_dir)
    ol_repo = git.Repo.init(ol_dir)

    def write(*parts, content="x"):
        with open(os.path.join(main_dir, *parts), "w") as f:
            f.write(content)

    # Authored files: the document, and the shared files it needs
    write("pubs", "mypub1", "main.tex", content="Hello")
    write("pubs", "shared", "references.bib", content="@article{a}")
    write("pubs", "shared", "template.cls", content="\\ProvidesClass{t}")
    # The map-paths copies, as they exist after a run
    write("pubs", "mypub1", "references.bib", content="@article{a}")
    write("pubs", "mypub1", "template.cls", content="\\ProvidesClass{t}")
    # A git-stored stage output (json-to-latex) and an uncached build artifact
    write("pubs", "mypub1", "results.tex", content="\\newcommand{\\r}{1}")
    write("pubs", "mypub1", "figures", "fig.pdf", content="build artifact")
    # The copies are gitignored, exactly as Calkit writes them
    with open(os.path.join(main_dir, ".gitignore"), "w") as f:
        f.write("/pubs/mypub1/references.bib\n/pubs/mypub1/template.cls\n")
    ck_info = {
        "pipeline": {
            "stages": {
                "shared-to-mypub1": {
                    "kind": "map-paths",
                    "paths": [
                        {
                            "kind": "file-to-dir",
                            "src": "pubs/shared/references.bib",
                            "dest": "pubs/mypub1",
                        },
                        {
                            "kind": "file-to-file",
                            "src": "pubs/shared/template.cls",
                            "dest": "pubs/mypub1/template.cls",
                        },
                    ],
                }
            }
        }
    }
    with open(os.path.join(main_dir, "calkit.yaml"), "w") as f:
        calkit.ryaml.dump(ck_info, f)
    dvc_yaml = {
        "stages": {
            "shared-to-mypub1": {
                "cmd": "calkit map-paths",
                "outs": [
                    {"pubs/mypub1/references.bib": {"cache": False}},
                    {"pubs/mypub1/template.cls": {"cache": False}},
                ],
            },
            "results-to-tex": {
                "cmd": "calkit latex from-json",
                "outs": [{"pubs/mypub1/results.tex": {"cache": False}}],
            },
            "build": {
                "cmd": "echo build",
                "outs": [{"pubs/mypub1/figures": {"cache": False}}],
            },
        }
    }
    with open(os.path.join(main_dir, "dvc.yaml"), "w") as f:
        calkit.ryaml.dump(dvc_yaml, f)
    main_repo.git.add(
        "pubs/mypub1/main.tex",
        "pubs/mypub1/results.tex",
        "pubs/shared/references.bib",
        "pubs/shared/template.cls",
        ".gitignore",
        "calkit.yaml",
        "dvc.yaml",
    )
    main_repo.git.commit(["-m", "Init project"])
    for name, content in [
        ("main.tex", "Hello"),
        ("references.bib", "@article{a, note={edited on Overleaf}}"),
        ("results.tex", "\\newcommand{\\r}{2}"),
    ]:
        with open(os.path.join(ol_dir, name), "w") as f:
            f.write(content)
    ol_repo.git.add(".")
    ol_repo.git.commit(["-m", "Overleaf state"])
    paths = calkit.overleaf.OverleafSyncPaths(
        main_repo=main_repo,
        overleaf_repo=ol_repo,
        path_in_project="pubs/mypub1",
        sync_info_for_path={},
        last_sync_commit=ol_repo.head.commit.hexsha,
    )
    # The map-paths destinations are found and resolved per mapping kind:
    # file-to-dir keeps the source's filename inside the destination
    assert paths.map_paths_outputs == {"references.bib", "template.cls"}
    assert paths.mapped_files == {"references.bib", "template.cls"}
    # The gitignored copies are still not "stored"
    assert "references.bib" not in paths.stored_files
    # ...but they are pushed, so Overleaf can compile the document. The
    # uncached build artifact still is not.
    assert set(paths.files_to_copy_to_overleaf) == {
        "main.tex",
        "references.bib",
        "results.tex",
        "template.cls",
    }
    # Nothing the pipeline produces comes back, whether it's gitignored
    # (references.bib) or stored in Git (results.tex)
    assert set(paths.files_to_copy_from_overleaf) == {"main.tex"}
    # ...and none of it is deleted from Overleaf either
    assert paths.stale_files_in_overleaf == []


def test_overleaf_sync_all_overleaf_files_are_pipeline_outputs(tmp_dir):
    # When every file on Overleaf is a pipeline output there is nothing to
    # pull, which leaves no paths to pass to git format-patch -- and an empty
    # pathspec after `--` means *everything* to Git, not nothing. Without a
    # guard, the sync pulls in exactly the edits it just decided to skip.
    main_dir = os.path.join(str(tmp_dir), "main")
    ol_dir = os.path.join(str(tmp_dir), "ol")
    ol_remote_dir = os.path.join(str(tmp_dir), "ol-remote")
    os.makedirs(os.path.join(main_dir, "pubs", "mypub1"))
    os.makedirs(ol_dir)
    main_repo = git.Repo.init(main_dir)
    ol_remote = git.Repo.init(path=ol_remote_dir, bare=True)
    ol_repo = git.Repo.init(ol_dir)
    generated = "\\newcommand{\\r}{1}"
    results_fpath = os.path.join(main_dir, "pubs", "mypub1", "results.tex")
    with open(results_fpath, "w") as f:
        f.write(generated)
    ck_info = {"pipeline": {"stages": {}}}
    with open(os.path.join(main_dir, "calkit.yaml"), "w") as f:
        calkit.ryaml.dump(ck_info, f)
    dvc_yaml = {
        "stages": {
            "results-to-tex": {
                "cmd": "calkit latex from-json",
                "outs": [{"pubs/mypub1/results.tex": {"cache": False}}],
            }
        }
    }
    with open(os.path.join(main_dir, "dvc.yaml"), "w") as f:
        calkit.ryaml.dump(dvc_yaml, f)
    main_repo.git.add("pubs/mypub1/results.tex", "calkit.yaml", "dvc.yaml")
    main_repo.git.commit(["-m", "Init project"])
    # Overleaf holds only that generated file, and it was edited there
    with open(os.path.join(ol_dir, "results.tex"), "w") as f:
        f.write(generated)
    ol_repo.git.add(".")
    ol_repo.git.commit(["-m", "Overleaf state"])
    last_sync_commit = ol_repo.head.commit.hexsha
    with open(os.path.join(ol_dir, "results.tex"), "w") as f:
        f.write("\\newcommand{\\r}{999}")
    ol_repo.git.commit(["results.tex", "-m", "Update on Overleaf"])
    ol_repo.git.remote(["add", "origin", ol_remote_dir])
    ol_repo.git.push(["--set-upstream", "origin", ol_repo.active_branch.name])
    paths = calkit.overleaf.OverleafSyncPaths(
        main_repo=main_repo,
        overleaf_repo=ol_repo,
        path_in_project="pubs/mypub1",
        sync_info_for_path={},
        last_sync_commit=last_sync_commit,
    )
    assert paths.paths_to_use_for_git_patch == []
    res = calkit.overleaf.sync(
        main_repo=main_repo,
        overleaf_repo=ol_repo,
        path_in_project="pubs/mypub1",
        sync_info_for_path={},
        last_sync_commit=last_sync_commit,
        print_info=lambda *a, **k: None,
    )
    assert res["patch"] is None
    # The Overleaf edit stayed on Overleaf, and our version was pushed back
    with open(results_fpath) as f:
        assert f.read() == generated
    with open(os.path.join(ol_dir, "results.tex")) as f:
        assert f.read() == generated
    assert ol_remote.head.commit.hexsha == ol_repo.head.commit.hexsha


def test_overleaf_sync_map_paths_edits_go_back_to_source(tmp_dir):
    # A map-paths copy is generated, so an edit made to it on Overleaf can't
    # stay there -- the next run overwrites it. It does have somewhere to go
    # though: the file the stage copies from. That applies whether the
    # mapping names a file or a directory, but not when the source is itself
    # produced by another stage, since the edit would be overwritten just the
    # same.
    main_dir = os.path.join(str(tmp_dir), "main")
    ol_dir = os.path.join(str(tmp_dir), "ol")
    ol_remote_dir = os.path.join(str(tmp_dir), "ol-remote")
    os.makedirs(os.path.join(main_dir, "pubs", "shared", "sections"))
    os.makedirs(os.path.join(main_dir, "pubs", "mypub1", "sections"))
    os.makedirs(os.path.join(main_dir, "generated"))
    os.makedirs(ol_dir)
    main_repo = git.Repo.init(main_dir)
    ol_remote = git.Repo.init(path=ol_remote_dir, bare=True)
    ol_repo = git.Repo.init(ol_dir)

    def write(*parts, content="x"):
        fpath = os.path.join(main_dir, *parts)
        with open(fpath, "w") as f:
            f.write(content)

    # Authored files and the copies a run puts in the document's folder
    write("pubs", "mypub1", "main.tex", content="Hello")
    write("pubs", "shared", "references.bib", content="@article{a}")
    write("pubs", "mypub1", "references.bib", content="@article{a}")
    write("pubs", "shared", "sections", "intro.tex", content="Intro")
    write("pubs", "mypub1", "sections", "intro.tex", content="Intro")
    # A map-paths source that is itself generated by another stage
    write("generated", "numbers.tex", content="\\newcommand{\\n}{1}")
    write("pubs", "mypub1", "numbers.tex", content="\\newcommand{\\n}{1}")
    # A source edited locally without a run since, so its copy is behind it
    write("pubs", "shared", "appendix.tex", content="Appendix, edited here")
    write("pubs", "mypub1", "appendix.tex", content="Appendix")
    with open(os.path.join(main_dir, ".gitignore"), "w") as f:
        f.write(
            "/pubs/mypub1/references.bib\n"
            "/pubs/mypub1/sections/\n"
            "/pubs/mypub1/numbers.tex\n"
            "/pubs/mypub1/appendix.tex\n"
            "/generated/\n"
        )
    ck_info = {
        "pipeline": {
            "stages": {
                "shared-to-mypub1": {
                    "kind": "map-paths",
                    "paths": [
                        {
                            "kind": "file-to-dir",
                            "src": "pubs/shared/references.bib",
                            "dest": "pubs/mypub1",
                        },
                        {
                            "kind": "dir-to-dir-merge",
                            "src": "pubs/shared/sections",
                            "dest": "pubs/mypub1/sections",
                        },
                        {
                            "kind": "file-to-file",
                            "src": "generated/numbers.tex",
                            "dest": "pubs/mypub1/numbers.tex",
                        },
                        {
                            "kind": "file-to-file",
                            "src": "pubs/shared/appendix.tex",
                            "dest": "pubs/mypub1/appendix.tex",
                        },
                    ],
                }
            }
        }
    }
    with open(os.path.join(main_dir, "calkit.yaml"), "w") as f:
        calkit.ryaml.dump(ck_info, f)
    dvc_yaml = {
        "stages": {
            "shared-to-mypub1": {
                "cmd": "calkit map-paths",
                "outs": [
                    {"pubs/mypub1/references.bib": {"cache": False}},
                    {"pubs/mypub1/sections": {"cache": False}},
                    {"pubs/mypub1/numbers.tex": {"cache": False}},
                    {"pubs/mypub1/appendix.tex": {"cache": False}},
                ],
            },
            "make-numbers": {
                "cmd": "python make_numbers.py",
                "outs": [{"generated/numbers.tex": {"cache": False}}],
            },
        }
    }
    with open(os.path.join(main_dir, "dvc.yaml"), "w") as f:
        calkit.ryaml.dump(dvc_yaml, f)
    main_repo.git.add(
        "pubs/mypub1/main.tex",
        "pubs/shared/references.bib",
        "pubs/shared/sections/intro.tex",
        "pubs/shared/appendix.tex",
        ".gitignore",
        "calkit.yaml",
        "dvc.yaml",
    )
    main_repo.git.commit(["-m", "Init project"])
    # Overleaf starts out matching what the last run produced
    os.makedirs(os.path.join(ol_dir, "sections"))
    for parts, content in [
        (("main.tex",), "Hello"),
        (("references.bib",), "@article{a}"),
        (("sections", "intro.tex"), "Intro"),
        (("numbers.tex",), "\\newcommand{\\n}{1}"),
        (("appendix.tex",), "Appendix"),
    ]:
        with open(os.path.join(ol_dir, *parts), "w") as f:
            f.write(content)
    ol_repo.git.add(".")
    ol_repo.git.commit(["-m", "Overleaf state"])
    last_sync_commit = ol_repo.head.commit.hexsha
    # A collaborator edits the bibliography, a mapped section, the copy whose
    # source is generated, and the document itself
    edited_bib = "@article{a, note={added on Overleaf}}"
    edited_intro = "Intro, with a sentence added on Overleaf"
    for parts, content in [
        (("references.bib",), edited_bib),
        (("sections", "intro.tex"), edited_intro),
        (("numbers.tex",), "\\newcommand{\\n}{999}"),
        (("appendix.tex",), "Appendix, edited on Overleaf"),
        (("main.tex",), "Hello, and more"),
    ]:
        with open(os.path.join(ol_dir, *parts), "w") as f:
            f.write(content)
    ol_repo.git.commit(["-a", "-m", "Update on Overleaf"])
    ol_repo.git.remote(["add", "origin", ol_remote_dir])
    ol_repo.git.push(["--set-upstream", "origin", ol_repo.active_branch.name])
    paths = calkit.overleaf.OverleafSyncPaths(
        main_repo=main_repo,
        overleaf_repo=ol_repo,
        path_in_project="pubs/mypub1",
        sync_info_for_path={},
        last_sync_commit=last_sync_commit,
    )
    # Only the copies whose source is authored can be written back to
    assert paths.map_paths_sources == {
        "references.bib": "pubs/shared/references.bib",
        "sections/intro.tex": "pubs/shared/sections/intro.tex",
        "appendix.tex": "pubs/shared/appendix.tex",
    }
    messages = []
    res = calkit.overleaf.sync(
        main_repo=main_repo,
        overleaf_repo=ol_repo,
        path_in_project="pubs/mypub1",
        sync_info_for_path={},
        last_sync_commit=last_sync_commit,
        print_info=lambda *a, **k: messages.append(" ".join(map(str, a))),
    )
    assert res["map_paths_propagated"] == {
        "references.bib": "pubs/shared/references.bib",
        "sections/intro.tex": "pubs/shared/sections/intro.tex",
    }
    # The edits landed in the files the stage copies from...
    with open(os.path.join(main_dir, "pubs", "shared", "references.bib")) as f:
        assert f.read() == edited_bib
    with open(
        os.path.join(main_dir, "pubs", "shared", "sections", "intro.tex")
    ) as f:
        assert f.read() == edited_intro
    # ...and in the copies, so this sync doesn't push the old version back
    with open(os.path.join(main_dir, "pubs", "mypub1", "references.bib")) as f:
        assert f.read() == edited_bib
    with open(os.path.join(ol_dir, "references.bib")) as f:
        assert f.read() == edited_bib
    # The sources are committed, since they live outside the synced folder
    assert res["committed_project"]
    committed = main_repo.git.show(["--name-only", "--format=", "HEAD"])
    assert "pubs/shared/references.bib" in committed
    assert "pubs/shared/sections/intro.tex" in committed
    assert not main_repo.git.diff(["HEAD", "--", "pubs/shared"])
    # The copy built from a generated file is reported instead, and neither
    # it nor its source is touched
    assert res["pipeline_outputs_changed_on_overleaf"] == [
        "appendix.tex",
        "numbers.tex",
        "references.bib",
        "sections/intro.tex",
    ]
    with open(os.path.join(main_dir, "generated", "numbers.tex")) as f:
        assert f.read() == "\\newcommand{\\n}{1}"
    # A source with edits of its own is left alone rather than overwritten,
    # since the two versions need merging by hand
    assert res["map_paths_diverged"] == {
        "appendix.tex": "pubs/shared/appendix.tex"
    }
    with open(os.path.join(main_dir, "pubs", "shared", "appendix.tex")) as f:
        assert f.read() == "Appendix, edited here"
    # Both sides are left alone, so Overleaf keeps its version rather than
    # having it overwritten by the copy we declined to update
    assert "appendix.tex" not in res["files_to_copy_to_overleaf"]
    with open(os.path.join(ol_dir, "appendix.tex")) as f:
        assert f.read() == "Appendix, edited on Overleaf"
    warned = [m for m in messages if m.startswith("Warning:")]
    assert len(warned) == 2
    assert "numbers.tex" in warned[0]
    assert "references.bib" not in warned[0]
    assert "pubs/shared/appendix.tex" in warned[1]
    # The ordinary bidirectional pull still happened
    with open(os.path.join(main_dir, "pubs", "mypub1", "main.tex")) as f:
        assert f.read() == "Hello, and more"
    assert ol_remote.head.commit.hexsha == ol_repo.head.commit.hexsha


def test_overleaf_sync_readiness_guards(tmp_dir):
    # Overleaf has no branches, so a sync is what everyone there sees. Two
    # things make that misleading: results that don't match the code that
    # made them, and a branch missing work that's already on the trunk.
    # Both are refused by default and both can be overridden.
    pid = str(uuid.uuid4())
    ol_repo = _make_temp_overleaf_project(pid)
    ol_repo.git.config(["receive.denyCurrentBranch", "ignore"])
    subprocess.run(["calkit", "init"], check=True)
    repo = git.Repo()
    tmp_remote = (
        Path(tempfile.gettempdir()) / "overleaf-sync-remotes" / pid
    ).as_posix()
    os.makedirs(tmp_remote, exist_ok=True)
    remote_repo = git.Repo.init(path=tmp_remote, bare=True)
    remote_repo.git.config(["receive.denyCurrentBranch", "ignore"])
    repo.git.remote(["add", "origin", tmp_remote])
    ol_url = calkit.overleaf.get_git_remote_url(pid, "no token")
    subprocess.run(
        [
            "calkit",
            "overleaf",
            "import",
            ol_url,
            "paper",
            "--title",
            "Test Pub",
        ],
        check=True,
    )
    default_branch = repo.active_branch.name
    repo.git.push(["--set-upstream", "origin", default_branch])
    # Only out-of-date stages that feed what's sent count, not the
    # document's own build, whose PDF isn't sent, or stages that don't feed
    # the document, with stage paths taken from their working directory
    ck_info = calkit.load_calkit_info()
    build_stage = ck_info["pipeline"]["stages"]["build-paper"]
    build_stage["wdir"] = "paper"
    build_stage["target_path"] = "main.tex"
    ck_info["pipeline"]["stages"]["unrelated"] = {
        "kind": "shell-command",
        "command": "echo other > other.txt",
        "environment": "_system",
        "outputs": ["other.txt"],
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    repo.git.commit(["calkit.yaml", "-m", "Add a stage"])
    res = subprocess.run(
        ["calkit", "overleaf", "sync", "--no-build"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    # A stage writing into the synced folder that hasn't run is refused
    ck_info["pipeline"]["stages"]["figure"] = {
        "kind": "shell-command",
        "command": "echo figure > figure.txt",
        "environment": "_system",
        "wdir": "paper",
        "outputs": ["figure.txt"],
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    repo.git.commit(["calkit.yaml", "-m", "Add a figure stage"])
    res = subprocess.run(
        ["calkit", "overleaf", "sync", "--no-build"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 1
    output = res.stdout + res.stderr
    assert "out-of-date stages: figure." in output
    assert "--allow-stale" in output
    res = subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    # A branch cut before work that's already on the default branch is
    # refused, since syncing it would take collaborators backwards
    behind_from = repo.head.commit.hexsha
    with open("notes.md", "w") as f:
        f.write("Something that landed on the default branch")
    repo.git.add("notes.md")
    repo.git.commit(["-m", "Add notes"])
    repo.git.push()
    repo.git.checkout(["-b", "stale-branch", behind_from])
    res = subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 1
    output = res.stdout + res.stderr
    assert "stale-branch" in output
    assert "--any-branch" in output
    res = subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale", "--any-branch"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    # A branch cut from the tip is fine, since it's missing nothing
    repo.git.checkout(default_branch)
    repo.git.checkout(["-b", "fresh-branch"])
    res = subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    # A sync elsewhere, e.g., on the hub, is pulled before syncing here,
    # rather than applying the same Overleaf edits again
    repo.git.checkout(default_branch)
    other = git.Repo.clone_from(
        tmp_remote, os.path.join(tempfile.mkdtemp(), "other")
    )
    with open(os.path.join(ol_repo.working_dir, "main.tex"), "w") as f:
        f.write("Written on Overleaf, synced elsewhere")
    ol_repo.git.commit(["-a", "-m", "Edit on Overleaf"])
    sync_cmd = ["calkit", "overleaf", "sync", "--allow-stale", "--no-build"]
    res = subprocess.run(
        sync_cmd, cwd=other.working_dir, capture_output=True, text=True
    )
    assert res.returncode == 0, res.stdout + res.stderr
    synced_elsewhere = other.head.commit.hexsha
    res = subprocess.run(sync_cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "new commit(s)" in res.stdout
    assert repo.head.commit.hexsha == synced_elsewhere
    with open(os.path.join("paper", "main.tex")) as f:
        assert f.read() == "Written on Overleaf, synced elsewhere"
    # Local commits are merged with ones synced elsewhere
    with open(os.path.join(other.working_dir, "paper", "main.tex"), "w") as f:
        f.write("Edited elsewhere")
    other.git.commit(["-a", "-m", "Edit elsewhere"])
    res = subprocess.run(
        sync_cmd, cwd=other.working_dir, capture_output=True, text=True
    )
    assert res.returncode == 0, res.stdout + res.stderr
    with open("notes.md", "w") as f:
        f.write("Local notes")
    repo.git.commit(["-a", "-m", "Edit notes"])
    res = subprocess.run(sync_cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    assert repo.is_ancestor(other.head.commit, repo.head.commit)
    with open(os.path.join("paper", "main.tex")) as f:
        assert f.read() == "Edited elsewhere"
    # Uncommitted edits the new commits would overwrite stop the sync, and
    # --no-pull skips pulling
    other.git.pull()
    with open(os.path.join(other.working_dir, "notes.md"), "w") as f:
        f.write("Notes edited elsewhere")
    other.git.commit(["-a", "-m", "Edit notes elsewhere"])
    other.git.push()
    with open("notes.md", "w") as f:
        f.write("Uncommitted notes")
    head = repo.head.commit.hexsha
    res = subprocess.run(sync_cmd, capture_output=True, text=True)
    assert res.returncode == 1
    assert "Pull them yourself" in res.stdout + res.stderr
    assert repo.head.commit.hexsha == head
    res = subprocess.run(
        sync_cmd + ["--no-pull", "--any-branch"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "new commit(s)" not in res.stdout
    # A merge already in progress is left alone
    repo.git.checkout("notes.md")
    merge_head = os.path.join(repo.git_dir, "MERGE_HEAD")
    with open(merge_head, "w") as f:
        f.write(repo.head.commit.hexsha + "\n")
    res = subprocess.run(sync_cmd, capture_output=True, text=True)
    assert res.returncode == 1
    assert "merge is in progress" in res.stdout + res.stderr
    assert os.path.isfile(merge_head)
    os.remove(merge_head)


def test_overleaf_push_and_pull(tmp_dir):
    # The guided commands wrap the same sync with the preparation steps that
    # otherwise have to be remembered: push sends the project's current state
    # one way, pull brings Overleaf's writing back.
    pid = str(uuid.uuid4())
    ol_repo = _make_temp_overleaf_project(pid)
    ol_repo.git.config(["receive.denyCurrentBranch", "ignore"])
    subprocess.run(["calkit", "init"], check=True)
    repo = git.Repo()
    tmp_remote = (
        Path(tempfile.gettempdir()) / "overleaf-sync-remotes" / pid
    ).as_posix()
    os.makedirs(tmp_remote, exist_ok=True)
    remote_repo = git.Repo.init(path=tmp_remote, bare=True)
    remote_repo.git.config(["receive.denyCurrentBranch", "ignore"])
    repo.git.remote(["add", "origin", tmp_remote])
    ol_url = calkit.overleaf.get_git_remote_url(pid, "no token")
    subprocess.run(
        [
            "calkit",
            "overleaf",
            "import",
            ol_url,
            "paper",
            "--title",
            "Test Pub",
        ],
        check=True,
    )
    repo.git.push(["--set-upstream", "origin", repo.active_branch.name])
    # A figure that only exists locally should reach Overleaf
    os.makedirs(os.path.join("paper", "figures"), exist_ok=True)
    with open(os.path.join("paper", "figures", "fig.txt"), "w") as f:
        f.write("A figure")
    repo.git.add("paper/figures/fig.txt")
    repo.git.commit(["-m", "Add a figure"])
    res = subprocess.run(
        [
            "calkit",
            "overleaf",
            "push",
            "--yes",
            "--no-pull",
            "--allow-stale",
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "Overleaf is up-to-date with this project" in res.stdout
    ol_dir = calkit.overleaf.get_project_dir(pid)
    assert os.path.isfile(os.path.join(ol_dir, "figures", "fig.txt"))
    # An edit made on Overleaf comes back with pull
    with open(os.path.join(ol_repo.working_dir, "main.tex"), "w") as f:
        f.write("This text was written on Overleaf")
    ol_repo.git.commit(["-a", "-m", "Update on Overleaf"])
    res = subprocess.run(
        [
            "calkit",
            "overleaf",
            "pull",
            "--yes",
            "--no-pull",
            "--allow-stale",
            "--no-run",
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    with open(os.path.join("paper", "main.tex")) as f:
        assert f.read() == "This text was written on Overleaf"


def test_overleaf_sync_push_path_edits_need_force(tmp_dir):
    # A push path says the project owns the file, so an edit made to one on
    # Overleaf would be silently destroyed by the next sync. Nothing
    # regenerates it, unlike a pipeline output, so the sync stops until the
    # user decides. Generated files under a push path keep their own warning.
    main_dir = os.path.join(str(tmp_dir), "main")
    ol_dir = os.path.join(str(tmp_dir), "ol")
    ol_remote_dir = os.path.join(str(tmp_dir), "ol-remote")
    os.makedirs(os.path.join(main_dir, "pub", "figures"))
    os.makedirs(ol_dir)
    main_repo = git.Repo.init(main_dir)
    ol_remote = git.Repo.init(path=ol_remote_dir, bare=True)
    ol_repo = git.Repo.init(ol_dir)
    for parts, content in [
        (("pub", "main.tex"), "Hello"),
        (("pub", "figures", "photo.txt"), "A hand-made figure"),
        (("pub", "figures", "plot.txt"), "A generated figure"),
    ]:
        with open(os.path.join(main_dir, *parts), "w") as f:
            f.write(content)
    dvc_yaml = {
        "stages": {
            "plot": {
                "cmd": "echo plot",
                "outs": [{"pub/figures/plot.txt": {"cache": False}}],
            }
        }
    }
    with open(os.path.join(main_dir, "dvc.yaml"), "w") as f:
        calkit.ryaml.dump(dvc_yaml, f)
    with open(os.path.join(main_dir, "calkit.yaml"), "w") as f:
        calkit.ryaml.dump({"pipeline": {"stages": {}}}, f)
    main_repo.git.add(
        "pub/main.tex",
        "pub/figures/photo.txt",
        "pub/figures/plot.txt",
        "dvc.yaml",
        "calkit.yaml",
    )
    main_repo.git.commit(["-m", "Init project"])
    os.makedirs(os.path.join(ol_dir, "figures"))
    for parts, content in [
        (("main.tex",), "Hello"),
        (("figures", "photo.txt"), "A hand-made figure"),
        (("figures", "plot.txt"), "A generated figure"),
    ]:
        with open(os.path.join(ol_dir, *parts), "w") as f:
            f.write(content)
    ol_repo.git.add(".")
    ol_repo.git.commit(["-m", "Overleaf state"])
    last_sync_commit = ol_repo.head.commit.hexsha
    ol_repo.git.remote(["add", "origin", ol_remote_dir])
    ol_repo.git.push(["--set-upstream", "origin", ol_repo.active_branch.name])
    sync_info = {"push_paths": ["figures"]}
    # Both files under the push path are edited on Overleaf
    for parts, content in [
        (("figures", "photo.txt"), "Replaced on Overleaf"),
        (("figures", "plot.txt"), "Replaced on Overleaf"),
    ]:
        with open(os.path.join(ol_dir, *parts), "w") as f:
            f.write(content)
    ol_repo.git.commit(["-a", "-m", "Update on Overleaf"])
    paths = calkit.overleaf.OverleafSyncPaths(
        main_repo=main_repo,
        overleaf_repo=ol_repo,
        path_in_project="pub",
        sync_info_for_path=sync_info,
        last_sync_commit=last_sync_commit,
    )
    # Only the authored one blocks; the generated one is reported separately
    assert paths.push_path_edits_on_overleaf == ["figures/photo.txt"]
    assert paths.pipeline_outputs_changed_on_overleaf == ["figures/plot.txt"]
    kwargs = dict(
        main_repo=main_repo,
        overleaf_repo=ol_repo,
        path_in_project="pub",
        sync_info_for_path=sync_info,
        last_sync_commit=last_sync_commit,
        print_info=lambda *a, **k: None,
    )
    with pytest.raises(RuntimeError, match="figures/photo.txt"):
        calkit.overleaf.sync(**kwargs)
    # Nothing was touched on either side by the refused sync
    with open(os.path.join(ol_dir, "figures", "photo.txt")) as f:
        assert f.read() == "Replaced on Overleaf"
    assert not main_repo.git.status("--porcelain")
    # With --force, the project's version wins
    res = calkit.overleaf.sync(**kwargs, force=True)
    assert res["push_path_edits_on_overleaf"] == ["figures/photo.txt"]
    with open(os.path.join(ol_dir, "figures", "photo.txt")) as f:
        assert f.read() == "A hand-made figure"
    with open(os.path.join(main_dir, "pub", "figures", "photo.txt")) as f:
        assert f.read() == "A hand-made figure"
    assert ol_remote.head.commit.hexsha == ol_repo.head.commit.hexsha


def test_overleaf_sync_drops_legacy_sync_paths(tmp_dir):
    # sync_paths stopped doing anything once every stored file started
    # syncing both ways, so a project carrying one gets it removed on the
    # next sync, and is told why.
    pid = str(uuid.uuid4())
    ol_repo = _make_temp_overleaf_project(pid)
    ol_repo.git.config(["receive.denyCurrentBranch", "ignore"])
    subprocess.run(["calkit", "init"], check=True)
    repo = git.Repo()
    tmp_remote = (
        Path(tempfile.gettempdir()) / "overleaf-sync-remotes" / pid
    ).as_posix()
    os.makedirs(tmp_remote, exist_ok=True)
    remote_repo = git.Repo.init(path=tmp_remote, bare=True)
    remote_repo.git.config(["receive.denyCurrentBranch", "ignore"])
    repo.git.remote(["add", "origin", tmp_remote])
    ol_url = calkit.overleaf.get_git_remote_url(pid, "no token")
    subprocess.run(
        [
            "calkit",
            "overleaf",
            "import",
            ol_url,
            "paper",
            "--title",
            "Test Pub",
            "--push-path",
            "figures",
        ],
        check=True,
    )
    # Nothing writes sync_paths anymore, so put one there as an older
    # version of Calkit would have
    ck_info = calkit.load_calkit_info()
    ck_info["overleaf_sync"]["paper"]["sync_paths"] = ["main.tex"]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    repo.git.add("calkit.yaml")
    repo.git.commit(["-m", "Add legacy sync_paths"])
    res = subprocess.run(
        ["calkit", "overleaf", "sync", "--allow-stale"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    assert "Removed 'sync_paths' from calkit.yaml" in res.stdout
    ck_info = calkit.load_calkit_info()
    assert "sync_paths" not in ck_info["overleaf_sync"]["paper"]
    # Push paths are kept, and the removal is committed rather than left
    # dirty in the working tree
    assert ck_info["overleaf_sync"]["paper"]["push_paths"] == ["figures"]
    assert not repo.git.status("--porcelain")


class _FakeWebClient(calkit.overleaf.WebClient):
    """Stands in for Overleaf's web app, holding a project's files."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.uploads: list[str] = []

    def download(self, project_id: str) -> bytes:
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for path, content in self.files.items():
                z.writestr(path, content)
        return buf.getvalue()

    def get_root_folder(self, project_id: str) -> dict:
        root: dict = {"_id": "root", "docs": [], "fileRefs": [], "folders": []}
        for path in self.files:
            folder = root
            *dirs, name = path.split("/")
            for d in dirs:
                subs = [f for f in folder["folders"] if f["name"] == d]
                if not subs:
                    subs = [
                        {"name": d, "docs": [], "fileRefs": [], "folders": []}
                    ]
                    folder["folders"].append(subs[0])
                folder = subs[0]
            key = "docs" if path.endswith((".tex", ".bib")) else "fileRefs"
            folder[key].append({"name": name, "_id": path})
        return root

    def upload(
        self, project_id: str, root_folder_id: str, path: str, content: bytes
    ) -> None:
        assert root_folder_id == "root"
        self.uploads.append(path)
        self.files[path] = content

    def delete(
        self, project_id: str, entity_type: str, entity_id: str
    ) -> None:
        del self.files[entity_id]


def test_overleaf_sync_with_session(tmp_dir, monkeypatch):
    overleaf = _FakeWebClient(
        {
            "main.tex": b"Initial text\n",
            "refs.bib": b"@article{a}\n",
        }
    )
    monkeypatch.setattr(
        "calkit.cli.overleaf._get_overleaf_auth", lambda: overleaf
    )
    # A build that writes what it's told to, or fails
    runs: list = []
    build_writes: dict[str, str] = {}

    def run(targets=None, single_item=False, **kwargs):
        runs.append((targets, single_item))
        if "fail" in build_writes:
            raise typer.Exit(1)
        for path, text in build_writes.items():
            with open(path, "a", newline="") as f:
                f.write(text)
        return {}

    pushes: list = []
    monkeypatch.setattr("calkit.cli.main.core.run", run)
    monkeypatch.setattr(
        "calkit.cli.main.core.push", lambda **kwargs: pushes.append(kwargs)
    )
    # The same line endings on every runner, since status compares bytes
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.autocrlf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "input")
    # The first push must work without push.autoSetupRemote, which CI sets
    # globally, and which no other config can turn back off
    git_config = os.path.join(tempfile.mkdtemp(), "config")
    open(git_config, "w").close()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", git_config)
    for role in ["AUTHOR", "COMMITTER"]:
        monkeypatch.setenv(f"GIT_{role}_NAME", "Calkit Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@calkit.org")
    subprocess.run(["calkit", "init"], check=True)
    repo = git.Repo()
    remote = tempfile.mkdtemp()
    git.Repo.init(path=remote, bare=True)
    repo.git.remote(["add", "origin", remote])
    url = "https://www.overleaf.com/project/abc123"
    res = runner.invoke(
        overleaf_app, ["import", url, "paper", "--title", "A paper"]
    )
    assert res.exit_code == 0, res.output
    with open("paper/main.tex") as f:
        assert f.read() == "Initial text\n"
    # Files are pulled from and pushed to Overleaf both ways, and a deletion
    # in the project deletes the file from Overleaf
    overleaf.files["main.tex"] += b"From Overleaf\n"
    os.makedirs("paper/figs")
    with open("paper/figs/fig.txt", "w", newline="") as f:
        f.write("A figure")
    # Dot files stay in the project and off Overleaf
    with open("paper/.gitignore", "w", newline="") as f:
        f.write("*.aux\n")
    repo.git.add(["paper/figs/fig.txt", "paper/.gitignore"])
    repo.git.commit(["-m", "Add figure"])

    def sync():
        res = runner.invoke(overleaf_app, ["sync", "--allow-stale"])
        assert res.exit_code == 0, res.output
        return res

    sync()
    with open("paper/main.tex") as f:
        assert f.read() == "Initial text\nFrom Overleaf\n"
    assert overleaf.files["figs/fig.txt"] == b"A figure"
    assert overleaf.uploads == ["figs/fig.txt"]
    assert not repo.git.status("--porcelain")
    # What came back is rebuilt by the document's own stage alone
    assert runs == [(["build-paper"], True)]
    # Only what the build wrote is saved, not other work or stray files next
    # to the document, and the outputs DVC tracks are pushed
    with open("scratch.txt", "w") as f:
        f.write("Other work\n")
    build_writes.update(
        {
            "dvc.lock": "schema: '2.0'\n",
            "paper/.gitignore": "/main.pdf\n",
            "paper/main.xyz": "Stray\n",
        }
    )
    overleaf.files["main.tex"] += b"Rebuilt\n"
    sync()
    assert runs[-1] == (["build-paper"], True)
    assert repo.head.commit.message.startswith("Rebuild paper")
    assert set(repo.head.commit.stats.files) == {
        "dvc.lock",
        "paper/.gitignore",
    }
    assert pushes == [{"targets": ["dvc"]}]
    assert set(repo.untracked_files) == {"scratch.txt", "paper/main.xyz"}
    os.remove("scratch.txt")
    os.remove("paper/main.xyz")
    build_writes.clear()
    # Stages the build depends on run too when asked for, and there's no
    # rebuild when asked not to or when nothing came back
    overleaf.files["main.tex"] += b"Upstream\n"
    res = runner.invoke(overleaf_app, ["sync", "--allow-stale", "--upstream"])
    assert res.exit_code == 0, res.output
    assert runs[-1] == (["build-paper"], False)
    n_runs = len(runs)
    overleaf.files["main.tex"] += b"Source only\n"
    res = runner.invoke(overleaf_app, ["sync", "--allow-stale", "--no-build"])
    assert res.exit_code == 0, res.output
    sync()
    assert len(runs) == n_runs
    # Local changes sent to Overleaf are rebuilt from too, even when the
    # pipeline isn't checked
    with open("paper/main.tex", "a", newline="") as f:
        f.write("Committed by hand\n")
    repo.git.commit(["paper/main.tex", "-m", "Edit by hand"])
    sync()
    assert runs[n_runs:] == [(["build-paper"], True)]
    # A failed build still saves and pushes what was synced
    build_writes["fail"] = ""
    overleaf.files["main.tex"] += b"Broken\n"
    res = sync()
    assert "Rebuilding failed" in res.output
    with git.Repo(remote) as remote_repo:
        pushed = remote_repo.git.show(f"{repo.active_branch}:paper/main.tex")
    assert pushed.endswith("Broken")
    assert not repo.git.status("--porcelain")
    build_writes.clear()
    # Local edits are committed before syncing, and the document is rebuilt
    # from them, since its own build being out-of-date doesn't stop a sync
    with open("paper/main.tex", "a", newline="") as f:
        f.write("Local edit\n")
    res = runner.invoke(overleaf_app, ["sync", "--no-commit"])
    assert res.exit_code != 0
    assert "Uncommitted changes found in paper" in res.output
    n_runs = len(runs)
    res = runner.invoke(overleaf_app, ["sync"])
    assert res.exit_code == 0, res.output
    assert overleaf.files["main.tex"].endswith(b"Local edit\n")
    assert "Update paper before Overleaf sync" in repo.git.log("--format=%s")
    assert runs[n_runs:] == [(["build-paper"], True)]
    assert not repo.git.status("--porcelain", "paper")
    # Changes elsewhere, whether edited, staged, or new, aren't committed and
    # don't stop a sync
    for name in ["edited.md", "staged.md"]:
        with open(name, "w") as f:
            f.write("Committed\n")
    repo.git.add(["edited.md", "staged.md", "dvc.yaml"])
    repo.git.commit(["-m", "Add notes"])
    for name in ["edited.md", "staged.md", "new.md"]:
        with open(name, "a") as f:
            f.write("Uncommitted\n")
    repo.git.add("staged.md")
    # A file the build writes to that already had changes is left out, since
    # they may not be the build's
    with open("dvc.lock", "a") as f:
        f.write("# Another stage\n")
    build_writes["dvc.lock"] = "# The build\n"
    ck_info = calkit.load_calkit_info()
    ck_info["description"] = "Uncommitted"
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    elsewhere = repo.git.status("--porcelain")
    overleaf.files["main.tex"] += b"From Overleaf again\n"
    with open("paper/main.tex") as f:
        text = f.read()
    with open("paper/main.tex", "w", newline="") as f:
        f.write("Another local edit\n" + text)
    res = runner.invoke(overleaf_app, ["sync"])
    assert res.exit_code == 0, res.output
    assert overleaf.files["main.tex"].startswith(b"Another local edit\n")
    with open("paper/main.tex") as f:
        assert "From Overleaf again" in f.read()
    assert repo.git.status("--porcelain") == elsewhere
    assert "uncommitted changes before it: dvc.lock" in res.output
    build_writes.clear()
    repo.git.reset("-q", "staged.md")
    repo.git.checkout(
        ["--", "edited.md", "staged.md", "calkit.yaml", "dvc.lock"]
    )
    os.remove("new.md")
    repo.git.rm("paper/figs/fig.txt")
    repo.git.commit(["-m", "Remove figure"])
    sync()
    assert "figs/fig.txt" not in overleaf.files
    # Nothing is sent when nothing changed
    overleaf.uploads.clear()
    sync()
    assert overleaf.uploads == []
    # On another machine there's no mirror, so the last sync is rebuilt from
    # the project history: edits on both sides survive rather than Overleaf
    # overwriting the project's
    calkit.git.rmtree(calkit.overleaf.get_project_dir("abc123"))
    overleaf.files["main.tex"] += b"More from Overleaf\n"
    with open("paper/refs.bib", "a", newline="") as f:
        f.write("@article{b}\n")
    repo.git.commit(["paper/refs.bib", "-m", "Add reference"])
    res = sync()
    assert "Rebuilding the last sync" in res.output
    with open("paper/main.tex") as f:
        assert f.read().endswith("More from Overleaf\n")
    with open("paper/refs.bib") as f:
        assert f.read() == "@article{a}\n@article{b}\n"
    assert overleaf.files["refs.bib"] == b"@article{a}\n@article{b}\n"
    assert overleaf.uploads == ["refs.bib"]
    # A dot file in the rebuilt last sync wasn't on Overleaf, so its absence
    # there isn't a deletion
    assert os.path.isfile("paper/.gitignore")
    assert ".gitignore" not in overleaf.files
    # Conflicting edits are resolved the same as with Git integration, with
    # what's staged elsewhere kept staged throughout
    overleaf.files["main.tex"] += b"Overleaf's ending\n"
    with open("paper/main.tex", "a", newline="") as f:
        f.write("Project's ending\n")
    repo.git.commit(["paper/main.tex", "-m", "Local edit"])
    with open("staged.md", "a") as f:
        f.write("Staged during a conflict\n")
    repo.git.add("staged.md")
    res = runner.invoke(overleaf_app, ["sync", "--allow-stale"])
    assert res.exit_code != 0
    with open("paper/main.tex") as f:
        assert ">>>>>>>" in f.read()
    with open("paper/main.tex", "w", newline="") as f:
        f.write("Resolved\n")
    n_runs = len(runs)
    res = runner.invoke(overleaf_app, ["sync", "--allow-stale", "--resolve"])
    assert res.exit_code == 0, res.output
    assert runs[n_runs:] == [(["build-paper"], True)]
    assert overleaf.files["main.tex"] == b"Resolved\n"
    assert repo.git.status("--porcelain", "staged.md") == "M  staged.md"
    repo.git.reset("-q", "staged.md")
    repo.git.checkout(["--", "staged.md"])
    # A map-paths copy isn't in Git, so the rebuilt last sync takes it from
    # its source at that commit, and a source edited since isn't overwritten
    # with Overleaf's older copy
    os.makedirs("shared")
    with open("shared/refs.bib", "w", newline="") as f:
        f.write("@article{shared}\n")
    shutil.copy("shared/refs.bib", "paper/shared.bib")
    ck_info = calkit.load_calkit_info()
    ck_info.setdefault("pipeline", {}).setdefault("stages", {})["share"] = {
        "kind": "map-paths",
        "paths": [
            {
                "kind": "file-to-file",
                "src": "shared/refs.bib",
                "dest": "paper/shared.bib",
            }
        ],
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    stage = {
        "cmd": "calkit map-paths",
        "deps": ["shared/refs.bib"],
        "outs": [{"paper/shared.bib": {"cache": False}}],
    }
    with open("dvc.yaml", "w") as f:
        calkit.ryaml.dump({"stages": {"share": stage}}, f)
    with open(".gitignore", "a") as f:
        f.write("/paper/shared.bib\n")
    repo.git.add(["shared", "calkit.yaml", "dvc.yaml", ".gitignore"])
    repo.git.commit(["-m", "Share references"])
    sync()
    assert overleaf.files["shared.bib"] == b"@article{shared}\n"
    with open("shared/refs.bib", "a", newline="") as f:
        f.write("@article{newer}\n")
    shutil.copy("shared/refs.bib", "paper/shared.bib")
    repo.git.commit(["shared/refs.bib", "-m", "Add shared reference"])
    calkit.git.rmtree(calkit.overleaf.get_project_dir("abc123"))
    sync()
    with open("shared/refs.bib") as f:
        assert f.read() == "@article{shared}\n@article{newer}\n"
    assert (
        overleaf.files["shared.bib"] == b"@article{shared}\n@article{newer}\n"
    )
    # An edit on Overleaf between download and upload stops the upload
    # rather than being overwritten, and the next sync merges it
    download = overleaf.download
    downloads = []

    def racing_download(project_id):
        downloads.append(project_id)
        if len(downloads) == 2:
            overleaf.files["refs.bib"] = (
                b"% Racing\n" + overleaf.files["refs.bib"]
            )
        return download(project_id)

    overleaf.download = racing_download  # type: ignore[method-assign]
    with open("paper/refs.bib", "a", newline="") as f:
        f.write("@article{c}\n")
    repo.git.commit(["paper/refs.bib", "-m", "Add another reference"])
    res = runner.invoke(overleaf_app, ["sync", "--allow-stale"])
    assert res.exit_code != 0
    assert "changed on Overleaf during the sync" in res.output
    assert overleaf.files["refs.bib"].startswith(b"% Racing\n")
    assert b"@article{c}" not in overleaf.files["refs.bib"]
    sync()
    expected = "% Racing\n@article{a}\n@article{b}\n@article{c}\n"
    with open("paper/refs.bib") as f:
        assert f.read() == expected
    assert overleaf.files["refs.bib"] == expected.encode()
    # Line endings Git converts aren't taken for edits made on Overleaf
    # during the sync
    overleaf.files["notes.txt"] = b"One\r\n"
    sync()
    with open("paper/notes.txt", "a", newline="") as f:
        f.write("Two\n")
    repo.git.commit(["paper/notes.txt", "-m", "Edit notes"])
    sync()
    assert overleaf.files["notes.txt"] == b"One\nTwo\n"
    # Status works from the mirror too
    res = runner.invoke(overleaf_app, ["status"])
    assert res.exit_code == 0, res.output
    assert "Changed files" not in res.output
    # Status rebuilds a missing last sync once, however often it's checked
    mirror_dir = calkit.overleaf.get_project_dir("abc123")
    calkit.git.rmtree(mirror_dir)
    res = runner.invoke(overleaf_app, ["status"])
    assert res.exit_code == 0, res.output
    assert "Rebuilding the last sync" in res.output
    # Overleaf's download on top of it matches, so nothing changed there
    assert "There have been 0 changes" in res.output
    assert "Changed files" not in res.output
    with git.Repo(mirror_dir) as mirror:
        n_commits = len(list(mirror.iter_commits()))
    res = runner.invoke(overleaf_app, ["status"])
    assert res.exit_code == 0, res.output
    assert "Rebuilding the last sync" not in res.output
    with git.Repo(mirror_dir) as mirror:
        assert len(list(mirror.iter_commits())) == n_commits
    # A last sync saved in a commit made by hand, e.g., after syncing with
    # --no-commit, may include edits that were never on Overleaf, so it isn't
    # rebuilt from
    overleaf.files["refs.bib"] += b"@article{d}\n"
    res = runner.invoke(overleaf_app, ["sync", "--allow-stale", "--no-commit"])
    assert res.exit_code == 0, res.output
    with open("paper/extra.tex", "w") as f:
        f.write("Only in the project\n")
    repo.git.add("paper/extra.tex")
    repo.git.commit(["-m", "Add a section"])
    calkit.git.rmtree(mirror_dir)
    res = runner.invoke(overleaf_app, ["sync", "--allow-stale"])
    assert res.exit_code != 0
    assert "Calkit didn't make" in res.output
    assert "extra.tex" not in overleaf.files
    # Without the last sync in the project history, syncing stops instead of
    # copying Overleaf's files over the project's, though status still works
    with open(calkit.overleaf.get_sync_info_fpath()) as f:
        info = json.load(f)
    info["paper"]["last_sync_commit"] = "deadbeef" * 5
    with open(calkit.overleaf.get_sync_info_fpath(), "w") as f:
        json.dump(info, f)
    calkit.git.rmtree(calkit.overleaf.get_project_dir("abc123"))
    overleaf.files["main.tex"] = b"Overwritten\n"
    res = runner.invoke(overleaf_app, ["sync", "--allow-stale"])
    assert res.exit_code != 0
    assert "last_sync_commit" in res.output
    with open("paper/main.tex") as f:
        assert f.read() == "Resolved\n"
    res = runner.invoke(overleaf_app, ["status"])
    assert res.exit_code == 0, res.output
    assert "Could not find the last sync" in res.output


class _GitOverleaf(_FakeWebClient):
    """Overleaf's web app serving the same project as its Git integration."""

    def __init__(self, repo: git.Repo) -> None:
        super().__init__({})
        self.repo = repo

    def _read(self) -> None:
        self.files = {
            str(obj.path): obj.data_stream.read()
            for obj in self.repo.head.commit.tree.traverse()
            if isinstance(obj, git.Blob)
        }

    def download(self, project_id: str) -> bytes:
        self._read()
        return super().download(project_id)

    def get_root_folder(self, project_id: str) -> dict:
        self._read()
        return super().get_root_folder(project_id)

    def upload(
        self, project_id: str, root_folder_id: str, path: str, content: bytes
    ) -> None:
        super().upload(project_id, root_folder_id, path, content)
        fpath = os.path.join(self.repo.working_dir, path)
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        with open(fpath, "wb") as f:
            f.write(content)
        self.repo.git.add(path)
        self.repo.git.commit(["-m", "Update on Overleaf."])

    def delete(
        self, project_id: str, entity_type: str, entity_id: str
    ) -> None:
        self.repo.git.rm(entity_id)
        self.repo.git.commit(["-m", "Update on Overleaf."])


def test_overleaf_sync_token_and_session(
    tmp_dir: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = str(uuid.uuid4())
    ol_repo = _make_temp_overleaf_project(pid)
    ol_repo.git.config(["receive.denyCurrentBranch", "updateInstead"])
    web = _GitOverleaf(ol_repo)
    auth: list = ["tok"]
    monkeypatch.setattr(
        "calkit.cli.overleaf._get_overleaf_auth", lambda: auth[0]
    )
    # Rebuilding after a sync is tested elsewhere
    monkeypatch.setattr("calkit.cli.main.core.run", lambda **kwargs: {})
    subprocess.run(["calkit", "init"], check=True)
    repo = git.Repo()
    remote = tempfile.mkdtemp()
    git.Repo.init(path=remote, bare=True)
    repo.git.remote(["add", "origin", remote])
    ol_url = calkit.overleaf.get_git_remote_url(pid, "tok")
    res = runner.invoke(
        overleaf_app, ["import", ol_url, "paper", "--title", "A paper"]
    )
    assert res.exit_code == 0, res.output
    clone_dir = calkit.overleaf.get_project_dir(pid)

    def edit_on_overleaf(text: str) -> None:
        with open(os.path.join(ol_repo.working_dir, "main.tex"), "a") as f:
            f.write(text)
        ol_repo.git.commit(["-am", "Update on Overleaf."])

    def edit_locally(text: str) -> None:
        with open("paper/refs.bib", "a") as f:
            f.write(text)
        repo.git.add("paper/refs.bib")
        repo.git.commit(["-m", "Edit references"])

    def sync() -> str:
        res = runner.invoke(overleaf_app, ["sync", "--allow-stale"])
        assert res.exit_code == 0, res.output
        info = calkit.overleaf.get_sync_info()["paper"]
        return str(info["last_sync_commit"])

    def on_overleaf(sha: str) -> bool:
        try:
            ol_repo.git.cat_file("-e", f"{sha}^{{commit}}")
            return True
        except git.GitCommandError:
            return False

    # With a session on a machine without the clone, the last sync is
    # recorded in a mirror Overleaf's Git integration doesn't have
    calkit.git.rmtree(clone_dir)
    auth[0] = web
    edit_on_overleaf("\nFrom Overleaf 1")
    edit_locally("@article{a}\n")
    last = sync()
    assert not on_overleaf(last)
    assert ol_repo.git.show("HEAD:refs.bib") == "@article{a}"
    # Back with the token, it's rebuilt in the clone, and with nothing to
    # send, the last sync is what's on Overleaf
    auth[0] = "tok"
    edit_on_overleaf("\nFrom Overleaf 2")
    res = runner.invoke(overleaf_app, ["sync", "--allow-stale"])
    assert res.exit_code == 0, res.output
    assert "Rebuilding the last sync" in res.output
    assert (
        calkit.overleaf.get_sync_info()["paper"]["last_sync_commit"]
        == ol_repo.head.commit.hexsha
    )
    with open("paper/main.tex") as f:
        assert f.read().endswith("From Overleaf 2")
    # A session used on the clone, e.g., while the token was rejected, makes
    # it a mirror until the token works again
    auth[0] = web
    edit_locally("@article{b}\n")
    last = sync()
    assert not on_overleaf(last)
    with git.Repo(clone_dir) as clone:
        assert calkit.overleaf.is_mirror(clone)
    # Then what the token sync sends goes on top of what Overleaf has
    auth[0] = "tok"
    edit_on_overleaf("\nFrom Overleaf 3")
    edit_locally("@article{c}\n")
    overleaf_head = ol_repo.head.commit
    last = sync()
    with git.Repo(clone_dir) as clone:
        assert not calkit.overleaf.is_mirror(clone)
    assert last == ol_repo.head.commit.hexsha
    assert ol_repo.head.commit.parents == (overleaf_head,)
    assert ol_repo.git.show("HEAD:refs.bib") == (
        "@article{a}\n@article{b}\n@article{c}"
    )
    with open("paper/main.tex") as f:
        assert f.read().endswith("From Overleaf 3")
    assert not repo.git.status("--porcelain")
    # A conflict after rebuilding the last sync is resolved as usual
    calkit.git.rmtree(clone_dir)
    auth[0] = web
    sync()
    auth[0] = "tok"
    edit_on_overleaf("\nOverleaf's ending")
    with open("paper/main.tex", "a") as f:
        f.write("\nProject's ending")
    repo.git.commit(["paper/main.tex", "-m", "Local edit"])
    res = runner.invoke(overleaf_app, ["sync", "--allow-stale"])
    assert res.exit_code != 0
    with open("paper/main.tex", "w") as f:
        f.write("Resolved\n")
    res = runner.invoke(overleaf_app, ["sync", "--allow-stale", "--resolve"])
    assert res.exit_code == 0, res.output
    assert ol_repo.git.show("HEAD:main.tex") == "Resolved"


def test_overleaf_credentials(monkeypatch):
    tokens_tried = []

    def get_repo(project_id, token):
        tokens_tried.append(token)
        return token

    def pull(repo):
        if repo == "expired":
            raise calkit.overleaf.AuthError("Authentication failed")
        if repo == "offline":
            raise RuntimeError("Network down")

    monkeypatch.setattr(calkit.overleaf, "get_repo", get_repo)
    monkeypatch.setattr(calkit.overleaf, "pull", pull)
    # Nothing's saved to the hub until a test says so
    hub_saved: dict = {}

    def hub_get(path, **kwargs):
        if path not in hub_saved:
            raise RuntimeError("Not found")
        return hub_saved[path]

    monkeypatch.setattr(calkit.hub, "get", hub_get)

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr("sys.stdin", Terminal())
    monkeypatch.setattr("sys.stdout", Terminal())
    monkeypatch.setattr("typer.prompt", lambda *a, **k: "fresh")
    saved = []
    monkeypatch.setattr(
        type(calkit.config.read()),
        "write",
        lambda self: saved.append(self.overleaf_token),
    )
    # A rejected token should prompt for a new one, save it, and retry
    repo, token = _get_pulled_overleaf_repo("abc", "expired")
    assert tokens_tried == ["expired", "fresh"]
    assert repo == token == "fresh"
    assert saved == ["fresh"]
    # Any other failure should exit with the error rather than prompt
    with pytest.raises(typer.Exit):
        _get_pulled_overleaf_repo("abc", "offline")
    # With nobody to answer a prompt, a rejected token should exit with advice
    monkeypatch.setattr("sys.stdin", io.StringIO())
    with pytest.raises(typer.Exit):
        _get_pulled_overleaf_repo("abc", "expired")
    assert saved == ["fresh"]
    # A newer token saved to the hub, e.g., from another computer, is used
    # instead, without asking
    hub_saved["/user/overleaf-token"] = {"access_token": "from-hub"}
    tokens_tried.clear()
    repo, token = _get_pulled_overleaf_repo("abc", "expired")
    assert tokens_tried == ["expired", "from-hub"]
    assert token == "from-hub" and saved == ["fresh", "from-hub"]
    # But not the one just rejected
    hub_saved["/user/overleaf-token"] = {"access_token": "expired"}
    with pytest.raises(typer.Exit):
        _get_pulled_overleaf_repo("abc", "expired")
    del hub_saved["/user/overleaf-token"]
    saved.remove("from-hub")
    # A rejected session should prompt for a new one the same way
    sessions_tried = []

    def pull_mirror(repo, client, project_id):
        session = client.http.cookies[calkit.overleaf.SESSION_COOKIE]
        sessions_tried.append(session)
        if session == "expired":
            raise calkit.overleaf.AuthError("Session expired")

    monkeypatch.setattr(calkit.overleaf, "get_mirror", lambda pid: "mirror")
    monkeypatch.setattr(calkit.overleaf, "pull_mirror", pull_mirror)
    monkeypatch.setattr(
        type(calkit.config.read()),
        "write",
        lambda self: saved.append(self.overleaf_session),
    )
    monkeypatch.setattr("sys.stdin", Terminal())
    repo, client = _get_pulled_overleaf_repo(
        "abc", calkit.overleaf.WebClient("expired")
    )
    assert repo == "mirror"
    assert isinstance(client, calkit.overleaf.WebClient)
    assert sessions_tried == ["expired", "fresh"]
    assert saved == ["fresh", "fresh"]
    monkeypatch.setattr("sys.stdin", io.StringIO())
    with pytest.raises(typer.Exit):
        _get_pulled_overleaf_repo("abc", calkit.overleaf.WebClient("expired"))
    # Logging in checks the session with Overleaf before storing it, and a
    # stored session is used when there's no Git token
    config = calkit.config.read()
    config.overleaf_token = None
    config.overleaf_session = None
    monkeypatch.setattr(calkit.config, "read", lambda: config)
    monkeypatch.setattr(calkit.overleaf.WebClient, "csrf_token", "tok")
    res = runner.invoke(overleaf_app, ["login", "--session", "abc"])
    assert res.exit_code == 0, res.output
    assert config.overleaf_session == "abc"
    assert isinstance(_get_overleaf_auth(), calkit.overleaf.WebClient)
    # With --hub, the session is also saved to the hub, and a failure there
    # is reported after it's stored locally
    puts = []
    monkeypatch.setattr(
        calkit.hub, "put", lambda path, json: puts.append((path, json))
    )
    res = runner.invoke(overleaf_app, ["login", "--session", "def", "--hub"])
    assert res.exit_code == 0, res.output
    assert puts == [("/user/overleaf-session", {"session": "def"})]
    assert config.overleaf_session == "def"

    def put_fails(path, json):
        raise RuntimeError("422: Overleaf didn't accept that session")

    monkeypatch.setattr(calkit.hub, "put", put_fails)
    res = runner.invoke(overleaf_app, ["login", "--session", "ghi", "--hub"])
    assert res.exit_code != 0
    assert "didn't accept" in res.output
    assert config.overleaf_session == "ghi"
    config.overleaf_token = calkit.config.KeyringOptionalSecret("tok")
    assert _get_overleaf_auth() == "tok"
    config.overleaf_session = None

    def reject(self):
        raise calkit.overleaf.AuthError("Overleaf rejected the session")

    monkeypatch.setattr(
        calkit.overleaf.WebClient, "csrf_token", property(reject)
    )
    res = runner.invoke(overleaf_app, ["login", "--session", "bad"])
    assert res.exit_code != 0
    assert "rejected" in res.output
    assert config.overleaf_session is None
    # With nothing in config, a token saved to the hub comes first, then a
    # session saved there, e.g., by the browser extension, however the user
    # signed in to the hub
    hub = {"/user/overleaf-session": {"session": "from-hub"}}
    signed_in = [False]

    def hub_get(path, **kwargs):
        assert kwargs["allow_login"] is False
        if not signed_in[0]:
            raise ValueError("No token found")
        if path not in hub:
            raise RuntimeError("404")
        return hub[path]

    monkeypatch.setattr(calkit.hub, "get", hub_get)
    config.overleaf_token = None
    config.token = None
    with pytest.raises(typer.Exit):
        _get_overleaf_auth()
    assert config.overleaf_session is None
    signed_in[0] = True
    auth = _get_overleaf_auth()
    assert isinstance(auth, calkit.overleaf.WebClient)
    assert auth.session == config.overleaf_session == "from-hub"
    config.overleaf_session = None
    hub["/user/overleaf-token"] = {"access_token": "olp_hub"}
    assert _get_overleaf_auth() == config.overleaf_token == "olp_hub"
    # A token on the hub comes before a session here too
    config.overleaf_token = None
    config.overleaf_session = "here"
    assert _get_overleaf_auth() == "olp_hub"
    config.overleaf_session = None
    # A rejected session is replaced by a newer one on the hub without
    # prompting or warning, but the same one again isn't retried, however
    # it's written
    config.overleaf_token = None
    sessions_tried.clear()
    hub["/user/overleaf-session"] = {"session": "fresh"}
    monkeypatch.setattr("sys.stdin", io.StringIO())
    warnings = []
    monkeypatch.setattr(
        "calkit.cli.overleaf.warn", lambda txt, **kw: warnings.append(txt)
    )
    _, client = _get_pulled_overleaf_repo(
        "abc", calkit.overleaf.WebClient("expired")
    )
    assert sessions_tried == ["expired", "fresh"]
    assert warnings == []
    hub["/user/overleaf-session"] = {"session": " overleaf_session2=expired\n"}
    with pytest.raises(typer.Exit):
        _get_pulled_overleaf_repo("abc", calkit.overleaf.WebClient("expired"))
    assert warnings == ["Session expired"]
    # A rejected Git token falls back to a browser session if there is one,
    # since tokens stop working when Premium ends, and is forgotten, unless
    # the hub has a newer token
    del hub["/user/overleaf-token"]
    config.overleaf_token = calkit.config.KeyringOptionalSecret("expired")
    config.overleaf_session = calkit.config.KeyringOptionalSecret("fresh")
    tokens_tried.clear()
    sessions_tried.clear()
    _, client = _get_pulled_overleaf_repo("abc", "expired")
    assert tokens_tried == ["expired"]
    assert isinstance(client, calkit.overleaf.WebClient)
    assert sessions_tried == ["fresh"]
    assert config.overleaf_token is None
    assert isinstance(_get_overleaf_auth(), calkit.overleaf.WebClient)
    # Nor is the hub's copy of it tried first again
    hub["/user/overleaf-token"] = {"access_token": "expired"}
    assert isinstance(_get_overleaf_auth(), calkit.overleaf.WebClient)
    assert config.overleaf_token is None
    del hub["/user/overleaf-token"]


def test_get_status_json(tmp_dir, monkeypatch):
    import calkit.browser_link
    import calkit.cli.overleaf

    def get_no_auth():
        print("Error: No overleaf_token set; run 'calkit overleaf login'")
        raise typer.Exit(1)

    tex = "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n"
    os.makedirs("paper")
    Path("paper/main.tex").write_text(tex)
    Path("calkit.yaml").write_text(
        "owner: me\nname: project\n"
        "overleaf_sync:\n  paper:\n"
        "    url: https://www.overleaf.com/project/abc123\n"
    )
    Path(".gitignore").write_text(".calkit/overleaf\n")
    repo = git.Repo.init(".", initial_branch="main")
    repo.git.add("-A")
    repo.git.commit("-qm", "Init")
    clone = Path(".calkit", "overleaf", "abc123")
    os.makedirs(clone)
    (clone / "main.tex").write_text(tex)
    clone_repo = git.Repo.init(clone)
    clone_repo.git.add("-A")
    clone_repo.git.commit("-qm", "Init")
    monkeypatch.setattr(calkit.browser_link, "_overleaf_auth", None)
    monkeypatch.setattr(calkit.browser_link, "_overleaf_pulled_at", {})
    monkeypatch.setattr(
        calkit.cli.overleaf, "_get_overleaf_auth", lambda: "token"
    )
    monkeypatch.setattr(
        calkit.cli.overleaf,
        "_get_pulled_overleaf_repo",
        lambda project_id, auth: (git.Repo(clone), auth),
    )
    Path("paper/main.tex").write_text(tex + "% More\n")
    repo.git.commit("-qam", "Edit")
    runner = CliRunner()
    res = runner.invoke(overleaf_app, ["status", "--json"])
    assert res.exit_code == 0, res.output
    [status] = json.loads(res.output)["statuses"]
    assert status["path"] == "paper"
    assert [f["project_path"] for f in status["files_to_push"]] == [
        "paper/main.tex"
    ]
    assert not status["in_sync"]
    res = runner.invoke(overleaf_app, ["status", "--json", "paper/main.tex"])
    assert json.loads(res.output)["statuses"] == [status]
    # Without credentials it says so, for an editor to ask for them
    monkeypatch.setattr(calkit.browser_link, "_overleaf_auth", None)
    monkeypatch.setattr(calkit.browser_link, "PULL_FRESH_SECONDS", 0)
    monkeypatch.setattr(calkit.cli.overleaf, "_get_overleaf_auth", get_no_auth)
    res = runner.invoke(overleaf_app, ["status", "--json"])
    assert res.exit_code == 1
    assert json.loads(res.output)["needs_login"]

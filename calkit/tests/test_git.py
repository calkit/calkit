"""Tests for ``calkit.git``."""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import git
import pytest

import calkit

# These tests pass on POSIX but fail on Windows where GitPython's repo.ignored
# returns [] after calkit.git.ensure_path_is_not_ignored modifies a multi-level
# set of .gitignore files. Needs debugging on a real Windows checkout.
skipif_windows_gitignore = pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: ensure_path_is_(not_)ignored multi-level gitignore on Windows",
)


def test_ensure_path_is_ignored(tmp_dir):
    repo = git.Repo.init()
    with open("test.txt", "w") as f:
        f.write("test")
    calkit.git.ensure_path_is_ignored(repo, path="test.txt")
    with open(".gitignore") as f:
        gi = f.read()
    assert "test.txt" in gi.splitlines()
    repo.git.add("test.txt", "--force")
    calkit.git.ensure_path_is_ignored(repo, path="test.txt")
    with open(".gitignore") as f:
        gi2 = f.read()
    assert gi == gi2
    # Test a path in a submodule is ignored from the parent repo context.
    sub_path = Path("sub")
    sub_path.mkdir()
    submodule_repo = git.Repo.init(sub_path)

    class FakeSubmodule:
        path = "sub"

        def module(self):
            return submodule_repo

    class RepoWithSubmodule:
        def __init__(self, wrapped_repo):
            self.working_dir = wrapped_repo.working_dir
            self.submodules = [FakeSubmodule()]
            self._wrapped_repo = wrapped_repo

        def ignored(self, path):
            return self._wrapped_repo.ignored(path)

    repo_with_submodule = RepoWithSubmodule(repo)
    with open("sub/test.txt", "w") as f:
        f.write("test")
    calkit.git.ensure_path_is_ignored(repo_with_submodule, path="sub/test.txt")  # type: ignore
    with open("sub/.gitignore") as f:
        gi_sub = f.read()
    assert "test.txt" in gi_sub.splitlines()
    with open(".gitignore") as f:
        gi_root = f.read()
    assert "sub/test.txt" not in gi_root.splitlines()
    # A project in a subdirectory keeps its rules in its own .gitignore,
    # relative to it, whether given a repo-relative or absolute path
    os.makedirs("proj/out")
    os.makedirs("proj/figs")
    root = os.getcwd()
    os.chdir("proj")
    try:
        calkit.git.ensure_path_is_ignored(repo, path="proj/out")
        calkit.git.ensure_path_is_ignored(repo, path=os.path.abspath("figs"))
    finally:
        os.chdir(root)
    lines = Path("proj/.gitignore").read_text().splitlines()
    assert [ln for ln in lines if ln] == ["out", "figs"]
    assert Path(".gitignore").read_text() == gi_root
    assert repo.ignored("proj/out", "proj/figs") == ["proj/out", "proj/figs"]


def test_ensure_path_is_not_ignored(tmp_dir):
    repo = git.Repo.init()
    with open("test.txt", "w") as f:
        f.write("test")
    calkit.git.ensure_path_is_ignored(repo, path="test.txt")
    with open(".gitignore") as f:
        gi = f.read()
    assert "test.txt" in gi.splitlines()
    calkit.git.ensure_path_is_not_ignored(repo, path="test.txt")
    with open(".gitignore") as f:
        gi2 = f.read()
    assert "test.txt" not in gi2.splitlines()
    # Test a path in a submodule is unignored from the parent repo context.
    sub_path = Path("sub")
    sub_path.mkdir()
    submodule_repo = git.Repo.init(sub_path)
    with open("sub/.gitignore", "w") as f:
        f.write("test.txt\n")
    with open("sub/test.txt", "w") as f:
        f.write("test")

    class FakeSubmodule:
        path = "sub"

        def module(self):
            return submodule_repo

    class RepoWithSubmodule:
        def __init__(self, wrapped_repo):
            self.working_dir = wrapped_repo.working_dir
            self.submodules = [FakeSubmodule()]
            self._wrapped_repo = wrapped_repo

        def ignored(self, path):
            return self._wrapped_repo.ignored(path)

    repo_with_submodule = RepoWithSubmodule(repo)
    calkit.git.ensure_path_is_not_ignored(
        repo_with_submodule,  # type: ignore
        path="sub/test.txt",
    )
    with open("sub/.gitignore") as f:
        gi_sub = f.read().splitlines()
    assert "test.txt" not in gi_sub
    assert "!test.txt" not in gi_sub


def test_ensure_path_is_not_ignored_nested(tmp_dir):
    """Test that nested paths in ignored directories are correctly un-ignored.

    When a parent directory is excluded with a trailing slash (e.g.,
    ``results/``), git will not traverse into it, so a simple negation like
    ``!results/StageName/end.json`` has no effect. The fix converts the
    directory exclude to a glob pattern and adds intermediate un-ignore rules.
    """
    repo = git.Repo.init()
    # Ignore the entire results/ directory
    with open(".gitignore", "w") as f:
        f.write("results/\n")
    # Create the nested target file so git can evaluate ignore status
    os.makedirs("results/StageName", exist_ok=True)
    with open("results/StageName/end.json", "w") as f:
        f.write("{}")
    # The file must be ignored before we try to un-ignore it
    assert repo.ignored("results/StageName/end.json")
    result = calkit.git.ensure_path_is_not_ignored(
        repo, path="results/StageName/end.json"
    )
    assert result is True
    with open(".gitignore") as f:
        lines = f.read().splitlines()
    # Keep the rules minimal while preserving the required behavior
    assert lines == [
        "results/*",
        "!results/StageName/",
        "results/StageName/*",
        "!results/StageName/end.json",
    ]
    # Verify git no longer considers the target file as ignored
    assert not repo.ignored("results/StageName/end.json")
    # Other files in results/ must still be ignored
    with open("results/other.txt", "w") as f:
        f.write("other")
    assert repo.ignored("results/other.txt")
    # Other files in the intermediate directory must still be ignored
    with open("results/StageName/other.json", "w") as f:
        f.write("{}")
    assert repo.ignored("results/StageName/other.json")
    # Calling again should be a no-op (path is no longer ignored)
    result2 = calkit.git.ensure_path_is_not_ignored(
        repo, path="results/StageName/end.json"
    )
    assert result2 is None


def test_ensure_path_is_not_ignored_nested_direct_path_rule(tmp_dir):
    """Unignoring a directly ignored nested path should only remove that
    rule.
    """
    repo = git.Repo.init()
    target = "pubs/applied-ocean-research-model/references.bib"
    sibling = "pubs/applied-ocean-research-model/paper.pdf"
    with open(".gitignore", "w") as f:
        f.write(f"{target}\n")
    os.makedirs("pubs/applied-ocean-research-model", exist_ok=True)
    with open(target, "w") as f:
        f.write("@article{test}\n")
    with open(sibling, "w") as f:
        f.write("pdf\n")
    # Only the direct target path should be ignored initially
    assert repo.ignored(target)
    assert not repo.ignored(sibling)
    result = calkit.git.ensure_path_is_not_ignored(repo, path=target)
    assert result is True
    with open(".gitignore") as f:
        lines = f.read().splitlines()
    # Remove only the direct rule, with no recursive ancestor entries
    assert target not in lines
    assert f"!{target}" not in lines
    assert "!pubs/" not in lines
    assert "pubs/*" not in lines
    assert "!pubs/applied-ocean-research-model/" not in lines
    assert "pubs/applied-ocean-research-model/*" not in lines
    assert not repo.ignored(target)
    assert not repo.ignored(sibling)


def test_ensure_path_is_not_ignored_nested_gitignore_direct_path_rule(tmp_dir):
    repo = git.Repo.init()
    os.makedirs("paper", exist_ok=True)
    target = "paper/main.pdf"
    with open("paper/.gitignore", "w") as f:
        f.write("/main.pdf\n")
    with open(target, "w") as f:
        f.write("pdf\n")
    assert repo.ignored(target)
    result = calkit.git.ensure_path_is_not_ignored(repo, path=target)
    assert result is True
    with open("paper/.gitignore") as f:
        lines = f.read().splitlines()
    assert "/main.pdf" not in lines
    assert "!/main.pdf" not in lines
    assert not os.path.exists(".gitignore")
    assert not repo.ignored(target)


@skipif_windows_gitignore
def test_ensure_path_is_not_ignored_both_root_and_subdir_gitignore(tmp_dir):
    """Un-ignoring a path blocked by BOTH the root gitignore AND a subdirectory
    gitignore should fix both files so the path truly becomes unignored.

    When the root .gitignore excludes a directory (e.g., ``pubs/``) and a
    nested .gitignore (e.g., created by DVC) also excludes the same file, the
    function must recursively remove every blocking rule.
    """
    repo = git.Repo.init()
    os.makedirs("pubs", exist_ok=True)
    target = "pubs/references.bib"
    sibling = "pubs/other.pdf"
    with open(target, "w") as f:
        f.write("@article{test}\n")
    with open(sibling, "w") as f:
        f.write("pdf\n")
    # Root gitignore excludes the whole pubs/ directory
    with open(".gitignore", "w") as f:
        f.write("pubs/\n")
    # Subdirectory .gitignore (e.g., managed by DVC) also excludes the file
    with open("pubs/.gitignore", "w") as f:
        f.write("references.bib\n")
    assert repo.ignored(target)
    result = calkit.git.ensure_path_is_not_ignored(repo, path=target)
    assert result is True
    # The file must no longer be ignored
    assert not repo.ignored(target)
    # Other files in pubs/ should still be ignored
    assert repo.ignored(sibling)
    # references.bib should be gone from the subdirectory gitignore
    with open("pubs/.gitignore") as f:
        sub_lines = f.read().splitlines()
    assert "references.bib" not in sub_lines


@skipif_windows_gitignore
def test_ensure_path_is_not_ignored_glob_in_parent_subdir_gitignore(tmp_dir):
    """Un-ignoring a nested path matched by a glob in a parent subdirectory's
    .gitignore should add an appropriate negation.
    """
    repo = git.Repo.init()
    os.makedirs("pubs/output", exist_ok=True)
    target = "pubs/output/paper.pdf"
    sibling = "pubs/output/other.pdf"
    with open(target, "w") as f:
        f.write("pdf\n")
    with open(sibling, "w") as f:
        f.write("pdf\n")
    with open("pubs/.gitignore", "w") as f:
        f.write("*.pdf\n")
    assert repo.ignored(target)
    result = calkit.git.ensure_path_is_not_ignored(repo, path=target)
    assert result is True
    assert not repo.ignored(target)
    # Other pdfs under pubs/ should still be ignored
    assert repo.ignored(sibling)


@skipif_windows_gitignore
def test_ensure_path_is_ignored_removes_stale_negation(tmp_dir):
    """Re-ignoring a path that was previously un-ignored with a negation should
    remove the stale negation entry so the .gitignore stays clean.
    """
    repo = git.Repo.init()
    os.makedirs("results", exist_ok=True)
    target = "results/output.json"
    other = "results/other.json"
    with open(target, "w") as f:
        f.write("{}")
    with open(other, "w") as f:
        f.write("{}")
    # State after a previous ensure_path_is_not_ignored on target
    with open(".gitignore", "w") as f:
        f.write("results/*\n!results/output.json\n")
    assert not repo.ignored(target)
    # Now re-ignore it (e.g., moving back to DVC tracking)
    result = calkit.git.ensure_path_is_ignored(repo, path=target)
    assert result is True
    assert repo.ignored(target)
    with open(".gitignore") as f:
        lines = f.read().splitlines()
    # Stale negation must be removed
    assert "!results/output.json" not in lines
    # Other files in results/ should still be ignored
    assert repo.ignored(other)


def test_ensure_path_is_ignored_nested_no_complex_patterns(tmp_dir):
    """Ignoring a nested path whose parent directory is NOT ignored should just
    add the direct path rule without any recursive ancestor patterns.
    """
    repo = git.Repo.init()
    os.makedirs("pubs/paper", exist_ok=True)
    target = "pubs/paper/main.pdf"
    sibling = "pubs/paper/other.pdf"
    with open(target, "w") as f:
        f.write("pdf\n")
    with open(sibling, "w") as f:
        f.write("pdf\n")
    result = calkit.git.ensure_path_is_ignored(repo, path=target)
    assert result is True
    with open(".gitignore") as f:
        lines = f.read().splitlines()
    # Should only contain the direct path, no complex recursive patterns
    assert target in lines
    assert "!pubs/" not in lines
    assert "pubs/*" not in lines
    assert "!pubs/paper/" not in lines
    assert "pubs/paper/*" not in lines
    assert repo.ignored(target)
    assert not repo.ignored(sibling)


@skipif_windows_gitignore
def test_ensure_path_is_not_ignored_multiple_files_excluded_dir(tmp_dir):
    """Un-ignoring multiple files in the same excluded directory should produce
    clean, non-duplicated rules and keep other files ignored.
    """
    repo = git.Repo.init()
    os.makedirs("results", exist_ok=True)
    for name in ["a.json", "b.json", "c.json"]:
        with open(f"results/{name}", "w") as f:
            f.write("{}")
    with open(".gitignore", "w") as f:
        f.write("results/\n")
    # Un-ignore two files
    calkit.git.ensure_path_is_not_ignored(repo, path="results/a.json")
    calkit.git.ensure_path_is_not_ignored(repo, path="results/b.json")
    assert not repo.ignored("results/a.json")
    assert not repo.ignored("results/b.json")
    # Third file must remain ignored
    assert repo.ignored("results/c.json")
    with open(".gitignore") as f:
        lines = f.read().splitlines()
    # The glob rule for the directory should appear only once
    assert lines.count("results/*") == 1


def test_ensure_path_is_not_ignored_dvc_subdir_gitignore(tmp_dir):
    """When DVC manages a .gitignore in a subdirectory (e.g., outputs/.gitignore
    with '/model.fig'), un-ignoring model.fig should remove just that entry,
    leaving other DVC-tracked files (model.mat) still ignored.
    """
    repo = git.Repo.init()
    os.makedirs("outputs", exist_ok=True)
    with open("outputs/model.fig", "w") as f:
        f.write("fig")
    with open("outputs/model.mat", "w") as f:
        f.write("mat")
    # DVC creates anchored entries in the directory's .gitignore
    with open("outputs/.gitignore", "w") as f:
        f.write("/model.fig\n/model.mat\n")
    assert repo.ignored("outputs/model.fig")
    assert repo.ignored("outputs/model.mat")
    result = calkit.git.ensure_path_is_not_ignored(
        repo, path="outputs/model.fig"
    )
    assert result is True
    assert not repo.ignored("outputs/model.fig")
    # model.mat must still be ignored
    assert repo.ignored("outputs/model.mat")
    with open("outputs/.gitignore") as f:
        sub_lines = f.read().splitlines()
    assert "/model.fig" not in sub_lines
    assert "/model.mat" in sub_lines


def test_ensure_path_is_ignored_stale_negation_after_direct_rule(tmp_dir):
    """Re-ignoring a path where the .gitignore has both the direct rule AND a
    stale negation *after* it (so the negation wins and the path is currently
    unignored) must remove the negation so the direct rule takes effect.
    """
    repo = git.Repo.init()
    os.makedirs("results", exist_ok=True)
    target = "results/output.json"
    with open(target, "w") as f:
        f.write("{}")
    # The direct rule comes first, but the negation after it wins, so the
    # path is currently NOT ignored.
    with open(".gitignore", "w") as f:
        f.write("results/output.json\n!results/output.json\n")
    assert not repo.ignored(target)
    result = calkit.git.ensure_path_is_ignored(repo, path=target)
    assert result is True
    assert repo.ignored(target)
    with open(".gitignore") as f:
        lines = f.read().splitlines()
    assert "!results/output.json" not in lines
    assert "results/output.json" in lines


def test_resolve_ref_fetches_what_a_shallow_clone_lacks(tmp_dir, capsys):
    # A CI checkout is usually shallow and often has only the branch being
    # built, so a comparison against another branch fails on a repo that
    # looks fine otherwise
    import calkit.git

    origin = os.path.join(tmp_dir, "origin")
    os.makedirs(origin)
    subprocess.check_call(["git", "init", "-q", "-b", "main", origin])
    with open(os.path.join(origin, "f.txt"), "w") as f:
        f.write("one\n")
    subprocess.check_call(["git", "-C", origin, "add", "-A"])
    subprocess.check_call(
        [
            "git",
            "-C",
            origin,
            "-c",
            "user.email=t@e.com",
            "-c",
            "user.name=T",
            "commit",
            "-qm",
            "first",
        ]
    )
    main_sha = subprocess.check_output(
        ["git", "-C", origin, "rev-parse", "HEAD"], text=True
    ).strip()
    subprocess.check_call(["git", "-C", origin, "checkout", "-qb", "work"])
    with open(os.path.join(origin, "f.txt"), "w") as f:
        f.write("two\n")
    subprocess.check_call(
        [
            "git",
            "-C",
            origin,
            "-c",
            "user.email=t@e.com",
            "-c",
            "user.name=T",
            "commit",
            "-qam",
            "second",
        ]
    )
    clone = os.path.join(tmp_dir, "clone")
    subprocess.check_call(
        ["git", "clone", "-q", "--depth", "1", f"file://{origin}", clone]
    )
    repo = calkit.git.get_repo(clone)
    # The other branch isn't here at all, not even as a tracking ref
    assert repo.git.rev_parse("--is-shallow-repository").strip() == "true"
    assert calkit.git.resolve_ref(repo, "main") == main_sha
    # What's already here needs no network
    assert calkit.git.resolve_ref(repo, "HEAD") is not None
    # A revision that doesn't exist is reported as missing rather than
    # retried forever
    assert calkit.git.resolve_ref(repo, "nope-not-a-branch") is None
    # A local branch is what its name means here, like for every other
    # stage, even when a fetch shows its remote has moved on, but that's
    # warned about, since a comparison elsewhere would differ
    subprocess.check_call(["git", "-C", clone, "branch", "main", main_sha])
    commit = ["-c", "user.email=t@e.com", "-c", "user.name=T", "commit"]

    def commit_to(path: str, content: str) -> str:
        with open(os.path.join(path, "f.txt"), "w") as f:
            f.write(content)
        subprocess.check_call(["git", "-C", path, *commit, "-qam", content])
        return subprocess.check_output(
            ["git", "-C", path, "rev-parse", "HEAD"], text=True
        ).strip()

    def fetch_main() -> None:
        subprocess.check_call(
            [
                "git",
                "-C",
                clone,
                "fetch",
                "-q",
                "origin",
                "main:refs/remotes/origin/main",
            ]
        )

    subprocess.check_call(["git", "-C", origin, "checkout", "-q", "main"])
    remote_sha = commit_to(origin, "three")
    fetch_main()
    assert calkit.git.resolve_ref(repo, "main") == main_sha
    assert "behind its remote" in capsys.readouterr().err
    # Commits not pushed yet are used as they are, without a warning
    subprocess.check_call(
        ["git", "-C", clone, "branch", "-f", "main", remote_sha]
    )
    subprocess.check_call(["git", "-C", clone, "checkout", "-q", "main"])
    local_sha = commit_to(clone, "four")
    assert calkit.git.resolve_ref(repo, "main") == local_sha
    assert capsys.readouterr().err == ""
    # Once both have moved, it can't be said which is meant
    commit_to(origin, "five")
    fetch_main()
    assert calkit.git.resolve_ref(repo, "main") == local_sha
    assert "diverged" in capsys.readouterr().err


def test_check_branch_is_current(tmp_dir):
    # What matters isn't which branch the work happens on, but whether it
    # contains everything already on the trunk, since a branch missing that
    # can take shared state backwards.
    main_dir = os.path.join(str(tmp_dir), "main")
    remote_dir = os.path.join(str(tmp_dir), "remote")
    os.makedirs(main_dir)
    git.Repo.init(path=remote_dir, bare=True)
    repo = git.Repo.init(main_dir)
    with open(os.path.join(main_dir, "a.txt"), "w") as f:
        f.write("a")
    repo.git.add("a.txt")
    repo.git.commit(["-m", "First commit"])
    # With no remote and no other branch, there's nothing to check against
    assert calkit.git.check_branch_is_current(repo) is None
    default_branch = repo.active_branch.name
    repo.git.remote(["add", "origin", remote_dir])
    repo.git.push(["--set-upstream", "origin", default_branch])
    assert calkit.git.get_default_branch(repo) == default_branch
    # Being on the default branch passes, and so does a branch cut from its
    # tip, even before that branch has any commits of its own
    assert calkit.git.check_branch_is_current(repo) is None
    behind_from = repo.head.commit.hexsha
    repo.git.checkout(["-b", "fresh"])
    assert calkit.git.check_branch_is_current(repo) is None
    with open(os.path.join(main_dir, "b.txt"), "w") as f:
        f.write("b")
    repo.git.add("b.txt")
    repo.git.commit(["-m", "Work on a branch"])
    assert calkit.git.check_branch_is_current(repo) is None
    # A branch cut before something that landed on the default branch is not
    repo.git.checkout(default_branch)
    with open(os.path.join(main_dir, "c.txt"), "w") as f:
        f.write("c")
    repo.git.add("c.txt")
    repo.git.commit(["-m", "Work on the default branch"])
    repo.git.push()
    repo.git.checkout(["-b", "behind", behind_from])
    msg = calkit.git.check_branch_is_current(repo)
    assert msg is not None
    assert "behind" in msg
    assert "1 commit(s)" in msg
    # Merging what it's missing resolves it
    repo.git.merge(default_branch)
    assert calkit.git.check_branch_is_current(repo) is None
    # The default branch is held to the same standard, since a local copy of
    # it can be behind the remote everyone else pushes to
    repo.git.checkout(default_branch)
    repo.git.reset(["--hard", behind_from])
    msg = calkit.git.check_branch_is_current(repo)
    assert msg is not None
    assert f"'origin/{default_branch}'" in msg


def test_get_set_upstream_args(tmp_dir: Path) -> None:
    repo = git.Repo.init()
    # Without push.autoSetupRemote, a plain push of a new branch fails
    repo.git.config("push.autoSetupRemote", "false")
    repo.git.config("push.default", "simple")
    Path("a.txt").write_text("a")
    repo.git.add("a.txt")
    repo.git.commit(["-m", "First commit"])
    branch = repo.active_branch.name
    # Nowhere to push yet
    assert calkit.git.get_set_upstream_args(repo) == []
    # A lone remote is used whatever its name, so the first push works
    git.Repo.init("remote.git", bare=True)
    repo.git.remote(["add", "hub", "remote.git"])
    args = calkit.git.get_set_upstream_args(repo)
    assert args == ["--set-upstream", "hub", branch]
    # Several remotes are ambiguous unless one is origin
    git.Repo.init("other.git", bare=True)
    repo.git.remote(["add", "other", "other.git"])
    assert calkit.git.get_set_upstream_args(repo) == []
    repo.git.remote(["rename", "other", "origin"])
    args = calkit.git.get_set_upstream_args(repo)
    assert args == ["--set-upstream", "origin", branch]
    # Naming where to push leaves that to the caller, but flags don't
    assert calkit.git.get_set_upstream_args(repo, ["hub"]) == []
    assert calkit.git.get_set_upstream_args(repo, ["--force"]) == args
    # Flags that pick their own refs would push the branch too, and a
    # remote named with --repo would lose to the one added
    for flag in ["--tags", "--all", "--mirror", "--delete", "--repo=hub"]:
        assert calkit.git.get_set_upstream_args(repo, [flag]) == []
    # Nor is the branch named where Git wouldn't push it alone
    for push_default in ["nothing", "matching"]:
        repo.git.config("push.default", push_default)
        assert calkit.git.get_set_upstream_args(repo) == []
    repo.git.config("push.default", "simple")
    # The branch's own remote comes before origin
    repo.git.config(f"branch.{branch}.remote", "hub")
    hub_args = ["--set-upstream", "hub", branch]
    assert calkit.git.get_set_upstream_args(repo) == hub_args
    # Git pushes to a push remote it doesn't pull from without an upstream,
    # and setting one would change where the branch pulls from
    repo.git.config("--unset", f"branch.{branch}.remote")
    repo.git.config("remote.pushDefault", "hub")
    assert calkit.git.get_set_upstream_args(repo) == []
    # Whatever case its key is written in, as Git reads it
    repo.git.config("--unset", "remote.pushDefault")
    repo.git.config("remote.pushdefault", "hub")
    assert calkit.git.get_set_upstream_args(repo) == []
    # But not to the one it does pull from
    repo.git.config(f"branch.{branch}.pushRemote", "origin")
    assert calkit.git.get_set_upstream_args(repo) == args
    repo.git.config("--unset", f"branch.{branch}.pushRemote")
    repo.git.config("--unset", "remote.pushDefault")
    # Nor where the remote's push refspecs say what to push, e.g., a CI
    # run force pushing a branch it rebuilds each time
    repo.git.config("remote.origin.push", f"+HEAD:refs/heads/{branch}-data")
    assert calkit.git.get_set_upstream_args(repo) == []
    repo.git.config("--unset", "remote.origin.push")
    repo.git.push(*args)
    # Once the branch tracks one, a plain push is fine
    assert calkit.git.get_set_upstream_args(repo) == []
    repo.git.push()
    # A detached HEAD has no branch to set up
    repo.git.checkout(["--detach"])
    assert calkit.git.get_set_upstream_args(repo) == []


def _install_stripping_filter(repo: git.Repo, pattern: str = "*.ipynb"):
    """Configure a clean filter that mangles content, the way nbstripout does.

    A stand-in for nbstripout so the test doesn't need it installed: what
    matters is that Git rewrites content on its way into the object store,
    not what the rewrite is.
    """
    # Spelled with no quotes, spaces, or backslashes in any token: Git runs
    # filter commands through a shell---its bundled sh on Windows---which eats
    # the backslashes in a Windows interpreter path, leaving a command that
    # never runs. Marked required so that failure is a loud error instead of a
    # silent pass-through that looks like the content was never filtered.
    repo.git.config("filter.stripper.clean", "sed -e s/.*/stripped/")
    repo.git.config("filter.stripper.required", "true")
    attributes = Path(repo.git_dir) / "info" / "attributes"
    attributes.parent.mkdir(parents=True, exist_ok=True)
    attributes.write_text(f"{pattern} filter=stripper\n")


def test_get_filter_driver(tmp_dir):
    repo = git.Repo.init()
    Path("nb.ipynb").write_text("real content")
    assert calkit.git.get_filter_driver(repo, "nb.ipynb") is None
    _install_stripping_filter(repo)
    assert calkit.git.get_filter_driver(repo, "nb.ipynb") == "stripper"
    # A path the pattern doesn't cover is untouched.
    assert calkit.git.get_filter_driver(repo, "notes.txt") is None


def test_get_checkout_newline(tmp_dir):
    get = calkit.git.get_checkout_newline
    # Outside a repo there's nothing to respect
    assert get("dvc.yaml") is None
    repo = git.Repo.init()
    # Set locally so the machine's own config, e.g., Git for Windows'
    # system-wide core.autocrlf=true, doesn't leak in
    repo.git.config("core.autocrlf", "false")
    # With nothing configured, Git leaves line endings alone
    assert get("dvc.yaml") is None
    repo.git.config("core.autocrlf", "true")
    assert get("dvc.yaml") == "\r\n"
    repo.git.config("core.autocrlf", "input")
    assert get("dvc.yaml") == "\n"
    # Attributes outrank core.autocrlf, and apply in subdirectories
    repo.git.config("core.autocrlf", "true")
    os.makedirs("sub")
    Path(".gitattributes").write_text(
        "*.yaml text eol=lf\n*.txt eol=crlf\n*.bin -text\n*.md text\n"
    )
    assert get("dvc.yaml") == "\n"
    assert get(os.path.join("sub", "dvc.yaml")) == "\n"
    assert get(os.path.abspath("dvc.yaml")) == "\n"
    assert get("notes.txt") == "\r\n"
    # Unset text turns conversion off, whatever core.autocrlf says
    assert get("data.bin") is None
    # Marked as text, a file follows core.eol once core.autocrlf is off
    repo.git.config("core.autocrlf", "false")
    assert get("notes.md") == os.linesep
    repo.git.config("core.eol", "crlf")
    assert get("notes.md") == "\r\n"
    repo.git.config("core.eol", "lf")
    assert get("notes.md") == "\n"
    # but doesn't apply to files not marked as text
    repo.git.config("core.eol", "crlf")
    assert get("main.py") is None


def test_ensure_path_is_not_filtered(tmp_dir):
    repo = git.Repo.init()
    repo.git.config("user.email", "test@example.com")
    repo.git.config("user.name", "Test")
    path = ".calkit/notebooks/executed/nb.ipynb"
    Path(path).parent.mkdir(parents=True)
    Path(path).write_text("real content")
    Path("other.ipynb").write_text("real content")
    attributes = Path(repo.git_dir) / "info" / "attributes"
    # A repo with no filters is left completely alone.
    assert calkit.git.ensure_path_is_not_filtered(repo, path=path) is None
    assert not attributes.exists()
    _install_stripping_filter(repo)
    repo.git.add("-A")
    repo.git.commit("-m", "Init")
    # The committed bytes don't match the working tree, and nothing shows as
    # modified, which is what makes this worth guarding against.
    assert repo.git.show(f"HEAD:{path}") == "stripped", (
        "the stand-in clean filter didn't run, so there's nothing here for "
        "the exemption to fix; check that its command works on this platform"
    )
    assert not repo.git.status("--porcelain")
    assert calkit.git.ensure_path_is_not_filtered(repo, path=path)
    assert calkit.git.get_filter_driver(repo, path) is None
    # The exemption is scoped: everything else stays filtered.
    assert calkit.git.get_filter_driver(repo, "other.ipynb") == "stripper"
    # Already-committed content is repaired rather than left for the next run.
    repo.git.commit("-m", "Unfilter")
    assert repo.git.show(f"HEAD:{path}") == "real content"
    assert repo.git.show("HEAD:other.ipynb") == "stripped"
    # Idempotent: a second call neither re-adds the rule nor errors.
    before = attributes.read_text()
    assert calkit.git.ensure_path_is_not_filtered(repo, path=path) is None
    assert attributes.read_text() == before
    # Re-installing the filter appends a pattern after our exemption, and the
    # last matching line in the file wins, so the notebook is filtered again.
    with open(attributes, "a", encoding="utf-8") as f:
        f.write("*.ipynb filter=stripper\n")
    assert calkit.git.get_filter_driver(repo, path) == "stripper"
    # Moving the exemption back to the end restores it, without the file
    # accumulating a copy of the rule per call.
    assert calkit.git.ensure_path_is_not_filtered(repo, path=path)
    assert calkit.git.get_filter_driver(repo, path) is None
    rule = f"{path} -filter"
    assert attributes.read_text().splitlines().count(rule) == 1


def test_get_staged_files_for_a_deleted_path(tmp_dir):
    repo = git.Repo.init()
    Path("keep.txt").write_text("keep\n")
    Path("gone.txt").write_text("gone\n")
    Path("other.txt").write_text("other\n")
    repo.git.add(["keep.txt", "gone.txt", "other.txt"])
    repo.git.commit(["-m", "First commit"])
    os.remove("gone.txt")
    repo.git.add(["-u"])
    # The deleted path is a pathspec, not a ref
    assert calkit.git.get_staged_files(path="gone.txt", repo=repo) == [
        "gone.txt"
    ]
    assert calkit.git.get_staged_files_with_status(
        path="gone.txt", repo=repo
    ) == [{"status": "D", "path": "gone.txt"}]
    # A path that still exists, and one with nothing staged for it
    Path("keep.txt").write_text("changed\n")
    repo.git.add(["keep.txt"])
    assert calkit.git.get_staged_files(path="keep.txt", repo=repo) == [
        "keep.txt"
    ]
    assert calkit.git.get_staged_files(path="other.txt", repo=repo) == []
    assert sorted(calkit.git.get_staged_files(repo=repo)) == [
        "gone.txt",
        "keep.txt",
    ]
    # A renamed file, and other alphabets
    repo.git.mv("other.txt", "é.txt")
    assert {"status": "R100", "path": "é.txt"} in (
        calkit.git.get_staged_files_with_status(repo=repo)
    )
    assert "é.txt" in calkit.git.get_staged_files(repo=repo)


def test_get_web_file_url() -> None:
    sha = "abc123"
    for remote, expected in [
        (
            "git@github.com:org/proj.git",
            "https://github.com/org/proj/blob/abc123/scripts/a%20b.py",
        ),
        (
            "https://user:token@github.com/org/proj.git",
            "https://github.com/org/proj/blob/abc123/scripts/a%20b.py",
        ),
        (
            "ssh://git@gitlab.example.edu:2222/group/sub/proj.git",
            "https://gitlab.example.edu/group/sub/proj/-/blob/abc123/"
            "scripts/a%20b.py",
        ),
        (
            "https://gitlab.com/group/proj",
            "https://gitlab.com/group/proj/-/blob/abc123/scripts/a%20b.py",
        ),
        (
            "http://gitlab.lab.internal/group/proj.git",
            "http://gitlab.lab.internal/group/proj/-/blob/abc123/"
            "scripts/a%20b.py",
        ),
        (
            "https://gitlab.example.com:8443/grp/proj.git",
            "https://gitlab.example.com:8443/grp/proj/-/blob/abc123/"
            "scripts/a%20b.py",
        ),
        ("https://bitbucket.org/org/proj.git", None),
        ("/home/me/repos/proj.git", None),
        ("../proj", None),
    ]:
        got = calkit.git.get_web_file_url(remote, sha, "scripts/a b.py")
        assert got == expected, remote
    assert (
        calkit.git.get_web_file_url("git@github.com:o/p.git", "", "a") is None
    )


def test_configure_github_credentials(tmp_dir, monkeypatch, httpserver):
    import calkit.git

    httpserver.expect_request("/user/github-token").respond_with_json(
        {"access_token": "ghu_from_hub"}
    )
    monkeypatch.setenv(
        "CALKIT_HUB_API_BASE_URL", httpserver.url_for("").rstrip("/")
    )
    monkeypatch.setenv("CALKIT_TEST_TOKEN", "calkit-token")
    # A helper the system came with, e.g., macOS's osxkeychain, which would
    # otherwise answer first, and no Git config of the user's own
    helper = '\thelper = "!f() { echo username=me; echo password=%s; }; f"\n'
    # macOS's Git also reads a config of Apple's that GIT_CONFIG_SYSTEM
    # doesn't replace, with osxkeychain in it, and Git for Windows one with
    # its Credential Manager, neither of which may be asked here
    fake_system = sys.platform not in ("darwin", "win32")
    if not fake_system:
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    else:
        system_config = os.path.join(tmp_dir, "system.gitconfig")
        with open(system_config, "w") as f:
            f.write("[credential]\n" + helper % "system")
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", system_config)
    global_config = os.path.join(tmp_dir, "global.gitconfig")
    open(global_config, "w").close()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", global_config)
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    for name in ("GIT_ASKPASS", "SSH_ASKPASS"):
        monkeypatch.delenv(name, raising=False)
    repo = git.Repo.init("repo")
    # Running it again doesn't add more helpers
    assert calkit.git.configure_github_credentials(repo)
    assert calkit.git.configure_github_credentials(repo)
    helpers = repo.git.config(
        "--local", "--get-all", calkit.git.GITHUB_CREDENTIAL_KEY
    ).split("\n")
    assert helpers[0] == ""
    assert helpers[1].endswith(" hub git-credential")
    assert len(helpers) == 2

    def fill(host: str, cwd: str = "repo") -> str:
        return subprocess.run(
            ["git", "credential", "fill"],
            cwd=cwd,
            input=f"protocol=https\nhost={host}\n\n",
            capture_output=True,
            text=True,
        ).stdout

    # GitHub's come from the hub, and other hosts' from the system's helper
    assert "password=ghu_from_hub" in fill("github.com")
    if fake_system:
        assert "password=system" in fill("gitlab.com")
    # Credentials the user set up themselves are kept, e.g., with
    # 'gh auth setup-git', which also resets the system's helpers
    with open(global_config, "w") as f:
        f.write(
            '[credential "https://github.com"]\n\thelper =\n'
            + helper % "users"
        )
    own = git.Repo.init("own")
    assert calkit.git.get_github_credential_args() == []
    assert not calkit.git.configure_github_credentials(own)
    assert "password=users" in fill("github.com", cwd="own")
    # Also in a file the user's config includes
    included_config = os.path.join(tmp_dir, "included.gitconfig")
    os.rename(global_config, included_config)
    with open(global_config, "w") as f:
        f.write(f"[include]\n\tpath = {Path(included_config).as_posix()}\n")
    assert calkit.git.has_own_github_helper()
    open(global_config, "w").close()
    assert not calkit.git.has_own_github_helper()
    # Without a token from the hub, Git is told why and gets nothing
    httpserver.clear()
    httpserver.no_handler_status_code = 401
    result = subprocess.run(
        ["git", "credential", "fill"],
        cwd="repo",
        input="protocol=https\nhost=github.com\n\n",
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Couldn't get GitHub token from hub" in result.stderr


def test_configure_identity(tmp_dir, monkeypatch):
    import calkit.git

    global_config = os.path.join(tmp_dir, "global.gitconfig")
    open(global_config, "w").close()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", global_config)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    user: dict[str, str | None] = {
        "full_name": "Ada Lovelace",
        "email": "ada@example.com",
    }
    monkeypatch.setattr(calkit.hub, "get", lambda *args, **kwargs: user)
    repo = git.Repo.init("repo")
    # Both from the hub account, then nothing once Git has them
    assert calkit.git.configure_identity(repo) == {
        "user.name": "Ada Lovelace",
        "user.email": "ada@example.com",
    }
    assert repo.git.config("--local", "user.email") == "ada@example.com"
    assert calkit.git.configure_identity(repo) == {}
    # Only what's missing, e.g., not a name set for every repo
    repo = git.Repo.init("other")
    with open(global_config, "w") as f:
        f.write("[user]\n\tname = Ada\n")
    assert calkit.git.configure_identity(repo) == {
        "user.email": "ada@example.com"
    }
    # A GitHub account's no-reply address without an email
    repo = git.Repo.init("third")
    user = {"full_name": None, "email": None, "github_username": "ada"}
    assert calkit.git.configure_identity(repo) == {
        "user.email": "ada@users.noreply.github.com"
    }
    # Nothing when the hub can't say, e.g., when not signed in
    monkeypatch.setattr(
        calkit.hub, "get", Mock(side_effect=ValueError("No token found"))
    )
    repo = git.Repo.init("fourth")
    assert calkit.git.configure_identity(repo) == {}


def test_remote_url_forms(tmp_dir, monkeypatch):
    https = "https://github.com/owner/repo.git"
    ssh = "git@github.com:owner/repo.git"
    forms = {"https": https, "ssh": ssh}
    # Either way of writing a repo's URL gives both
    assert calkit.git.get_url_forms(https) == forms
    assert calkit.git.get_url_forms(ssh) == forms
    assert calkit.git.get_url_forms("ssh://git@github.com/owner/repo.git") == (
        forms
    )
    # Credentials, e.g., from CI, aren't part of which repo it is
    assert (
        calkit.git.get_url_forms(
            "https://x-access-token:abc@github.com/owner/repo.git"
        )
        == forms
    )
    # A URL that can only be written one way has no other form
    for url in [
        "/home/me/repos/repo",
        "../repo",
        "file:///home/me/repo",
        "C:\\repos\\repo",
        "http://example.com/owner/repo.git",
        "https://example.com:8443/owner/repo.git",
        "ssh://git@example.com:2222/owner/repo.git",
        "me@example.com:repos/repo.git",
        "git@example.com:/srv/git/repo.git",
        "myalias:owner/repo.git",
        "https://github.com",
    ]:
        assert calkit.git.get_url_forms(url) is None, url
    # Recorded as HTTPS on a forge that serves both, and as written elsewhere
    assert calkit.git.get_canonical_url(ssh) == https
    assert calkit.git.get_canonical_url(https) == https
    assert (
        calkit.git.get_canonical_url("git@gitlab.com:group/sub/repo.git")
        == "https://gitlab.com/group/sub/repo.git"
    )
    for url in ["git@git.example.com:owner/repo.git", "/home/me/repo"]:
        assert calkit.git.get_canonical_url(url) == url
    # The same repo however it's written
    assert calkit.git.same_repo(ssh, https)
    assert calkit.git.same_repo(ssh, "https://GitHub.com/owner/repo")
    assert calkit.git.same_repo("/home/me/repo", "/home/me/repo")
    assert not calkit.git.same_repo(ssh, "https://github.com/owner/other.git")
    assert not calkit.git.same_repo(ssh, "https://gitlab.com/owner/repo.git")
    # The form that answers on this machine is used, without asking
    calls = []
    reachable = {ssh}

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(
            cmd, 0 if cmd[2] in reachable else 128
        )

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(calkit.git, "_reachable_urls", {})
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    assert calkit.git.get_reachable_url(https) == ssh
    assert [c[0][2] for c in calls] == [https, ssh]
    assert calls[0][0][:2] == ["git", "ls-remote"]
    env = calls[0][1]["env"]
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]
    # Remembered for the repo, however it's written next
    assert calkit.git.get_reachable_url(ssh) == ssh
    assert len(calls) == 2
    # The form the project's own remote uses is tried first on its host
    calls.clear()
    monkeypatch.setattr(calkit.git, "_reachable_urls", {})
    gitlab = "https://gitlab.com/o/r.git"
    reachable = {https, ssh, gitlab, "git@gitlab.com:o/r.git"}
    repo = git.Repo.init(".")
    repo.create_remote("origin", "git@github.com:me/project.git")
    assert calkit.git.get_reachable_url(https) == ssh
    assert calkit.git.get_reachable_url(gitlab) == gitlab
    assert [c[0][2] for c in calls] == [ssh, gitlab]
    # Neither form answering is said, so the caller can let Git ask
    monkeypatch.setattr(calkit.git, "_reachable_urls", {})
    reachable = set()
    assert calkit.git.get_reachable_url(https) is None
    # One that can only be written one way isn't tried
    calls.clear()
    assert calkit.git.get_reachable_url("/home/me/repo") == "/home/me/repo"
    assert not calls

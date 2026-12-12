"""Git-related functionality."""

from __future__ import annotations

import os
import re
import shutil
import stat
import sys
import warnings
from os import PathLike
from pathlib import Path
from typing import Any, Callable

import git
from git.exc import InvalidGitRepositoryError

__all__ = ["InvalidGitRepositoryError", "get_repo"]

# Marks the block of exemptions ensure_path_is_not_filtered maintains, so
# it's clear in a file Calkit shares with whatever installed the filter.
CALKIT_ATTRIBUTES_COMMENT = (
    "# Added by Calkit: pipeline outputs must be committed unfiltered"
)


def rmtree(path: str) -> None:
    """Remove a directory, including Git's and DVC's read-only files, which
    Windows won't delete otherwise.
    """

    def make_writable(func: Callable, p: str, _: Any) -> None:
        os.chmod(p, stat.S_IWRITE)
        func(p)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=make_writable)
    else:
        shutil.rmtree(path, onerror=make_writable)


def get_repo(path: str | None = None) -> git.Repo:
    """Return a git.Repo for ``path`` (or cwd), searching parent dirs.

    Prefer this over bare ``git.Repo()`` so that commands run from inside
    a subproject folder (plain subdirectory of a parent git repo) correctly
    discover the enclosing repo instead of raising InvalidGitRepositoryError
    or, worse, initializing a new nested repo.
    """
    return git.Repo(path, search_parent_directories=True)


def get_main_worktree_dir(repo: git.Repo) -> str | None:
    """Return the directory of the main checkout among ``repo``'s worktrees,
    or None if there isn't one, e.g., the repo is bare.

    Not from ``git worktree list``, which gives a submodule's Git dir, nor
    the common Git dir's parent, which is the superproject's ``.git`` there.
    """
    common = os.path.abspath(repo.common_dir)
    if os.path.realpath(repo.git_dir) == os.path.realpath(common):
        tree = repo.working_tree_dir
        return None if tree is None else str(tree)
    main = git.Repo(common)
    if main.bare:
        return None
    # A submodule's Git dir records its checkout
    worktree = main.config_reader("repository").get_value(
        "core", "worktree", ""
    )
    if worktree:
        return os.path.normpath(os.path.join(common, str(worktree)))
    if os.path.basename(common) == ".git":
        return os.path.dirname(common)
    # E.g., from 'git init --separate-git-dir', which records none
    return None


def get_default_branch(repo: git.Repo) -> str | None:
    """The name of the project's default branch, e.g., ``main``.

    Determined from the remote's HEAD when there is one, since that's what
    the hosting service considers the trunk, and falls back to whichever
    conventional name the repo actually has. Returns None if neither
    answers, e.g., in a repo with no commits.
    """
    try:
        ref = repo.remotes.origin.refs.HEAD.reference.name
        # e.g., 'origin/main'
        return ref.split("/", 1)[1] if "/" in ref else ref
    except Exception:
        pass
    local_branches = set()
    try:
        local_branches = {h.name for h in repo.heads}
    except Exception:
        pass
    remote_branches = set()
    try:
        remote_branches = {
            r.name.split("/", 1)[1]
            for r in repo.remotes.origin.refs
            if "/" in r.name
        }
    except Exception:
        pass
    for candidate in ["main", "master"]:
        if candidate in local_branches or candidate in remote_branches:
            return candidate
    return None


def get_set_upstream_args(
    repo: git.Repo, push_args: list[str] | None = None
) -> list[str]:
    """Arguments that let a plain ``git push`` publish a new branch.

    Git refuses to push a branch with no upstream unless
    ``push.autoSetupRemote`` is on, so the first push of a project, e.g.,
    right after connecting it to a hub, would fail. Returns nothing when
    the branch already tracks one, ``push_args`` say what or where to
    push, Git pushes to a remote other than the one it pulls from, the
    remote's push refspecs say what to push, or there's no obvious remote
    to choose.
    """

    def get_config(key: str) -> str:
        # Through Git, since its keys are case-insensitive and config files
        # can include others
        return str(repo.git.config("--get", key, with_exceptions=False))

    # These pick their own refs, so naming the branch would change them
    ref_flags = {
        "--all",
        "--branches",
        "--mirror",
        "--tags",
        "--delete",
        "-d",
        "--prune",
    }
    for arg in push_args or []:
        if not arg.startswith("-") or arg in ref_flags:
            return []
        # A remote named this way loses to one given as an argument
        if arg == "--repo" or arg.startswith("--repo="):
            return []
    # Neither pushes just the current branch, which naming it would do
    if get_config("push.default") in ("nothing", "matching"):
        return []
    try:
        branch = repo.active_branch
    except TypeError:
        # Detached HEAD
        return []
    if branch.tracking_branch() is not None:
        return []
    push_remote = get_config(f"branch.{branch.name}.pushRemote") or get_config(
        "remote.pushDefault"
    )
    pull_remote = get_config(f"branch.{branch.name}.remote")
    # Git already pushes a new branch to a push remote that isn't the one
    # it pulls from, and setting an upstream would change where it pulls
    if push_remote and push_remote != (pull_remote or "origin"):
        return []
    remote_names = [r.name for r in repo.remotes]
    if push_remote:
        remote = push_remote
    elif pull_remote in remote_names:
        remote = pull_remote
    elif "origin" in remote_names:
        remote = "origin"
    elif len(remote_names) == 1:
        remote = remote_names[0]
    else:
        return []
    # Git pushes what the remote's push refspecs say, which naming the
    # branch would override
    if get_config(f"remote.{remote}.push"):
        return []
    return ["--set-upstream", remote, branch.name]


def get_n_unpushed_commits(repo: git.Repo | None = None) -> int:
    """How many commits the current branch has that its upstream doesn't,
    as of the last fetch, or zero with no upstream.
    """
    if repo is None:
        repo = get_repo()
    if repo.head.is_detached:
        return 0
    upstream = repo.active_branch.tracking_branch()
    if upstream is None or not upstream.is_valid():
        return 0
    return int(repo.git.rev_list("--count", f"{upstream.name}..HEAD"))


def check_branch_is_current(
    repo: git.Repo, branch: str | None = None, fetch: bool = True
) -> str | None:
    """Check that the checked-out branch contains everything on the default
    branch, returning a message describing the problem if it doesn't.

    A branch cut from the default branch's tip passes -- what matters is
    that no work already on the trunk is missing, not which branch the work
    happens on. The default branch itself is checked the same way, since a
    local copy of it can be behind the remote. Returns None when the check
    passes or when there's nothing to check against (no remote, no default
    branch, or a repo whose refs can't be resolved).
    """
    if branch is None:
        branch = get_default_branch(repo)
    if branch is None:
        return None
    try:
        current = repo.active_branch.name
    except Exception:
        # Detached HEAD, e.g., a CI checkout of a tag
        current = None
    if fetch and repo.remotes:
        try:
            repo.git.fetch("origin", branch)
        except Exception:
            pass
    # Prefer the remote's copy, since that's the shared state; a local
    # default branch can itself be behind
    ref = None
    for candidate in [f"origin/{branch}", branch]:
        try:
            if repo.git.rev_parse("--verify", "--quiet", candidate):
                ref = candidate
                break
        except Exception:
            continue
    if ref is None:
        return None
    try:
        tip = str(repo.git.rev_parse(ref)).strip()
        merge_base = str(repo.git.merge_base("HEAD", ref)).strip()
    except Exception:
        return None
    if merge_base == tip:
        return None
    try:
        behind = str(repo.git.rev_list("--count", f"HEAD..{ref}")).strip()
    except Exception:
        behind = "some"
    return (
        f"Branch '{current or 'HEAD'}' is missing {behind} commit(s) from "
        f"'{ref}'"
    )


def get_staged_files(
    path: str | None = None, repo: git.Repo | None = None
) -> list[str]:
    """Get a list of staged files for the repo at ``path`` or the provided
    repo.
    """
    if repo is None:
        repo = get_repo(path)
    # Null-separated, since Git quotes other alphabets otherwise
    cmd = ["--staged", "--name-only", "-z"]
    if path is not None:
        # A staged deletion's path is gone, so Git would read it as a ref
        cmd += ["--", path]
    diff = repo.git.diff(cmd)
    paths = diff.split("\0")
    return [p for p in paths if p]


def get_changed_files(
    path: str | None = None, repo: git.Repo | None = None
) -> list[str]:
    """Get a list of files that have been changed but not staged."""
    if repo is None:
        repo = get_repo(path)
    return [
        item.a_path
        for item in repo.index.diff(None)
        if item.a_path is not None
    ]


def get_paths_in_dir(
    repo: git.Repo, paths: list[str], dir_path: str
) -> list[str]:
    """Those of ``paths``, which Git lists from the top of the repo, in a
    folder of it, e.g., a project's, relative to the working directory.
    """
    top_dir = os.path.realpath(str(repo.working_tree_dir))
    dir_path = os.path.realpath(dir_path)
    cwd = os.path.realpath(".")
    prefix = os.path.normcase(os.path.join(dir_path, ""))
    in_dir = []
    for path in paths:
        # Git lists them with forward slashes on every OS
        full_path = os.path.normpath(os.path.join(top_dir, path))
        if os.path.normcase(full_path).startswith(prefix):
            in_dir.append(os.path.relpath(full_path, cwd).replace(os.sep, "/"))
    return in_dir


def get_untracked_files(
    path: str | None = None, repo: git.Repo | None = None
) -> list[str]:
    """Get a list of untracked files."""
    if repo is None:
        repo = get_repo(path)
    return repo.untracked_files


def get_staged_files_with_status(
    path: str | None = None, repo: git.Repo | None = None
) -> list[dict]:
    if repo is None:
        repo = get_repo(path)
    cmd = ["--staged", "--name-status", "-z"]
    if path is not None:
        # A staged deletion's path is gone, so Git would read it as a ref
        cmd += ["--", path]
    fields = iter(repo.git.diff(cmd).split("\0"))
    res = []
    for status in fields:
        # Make sure it's not empty, e.g., after the last null
        if status:
            path = next(fields)
            # A rename or copy is reported as the old path and then the new
            # one, and the commit is about the new one
            if status[0] in "RC":
                path = next(fields)
            res.append({"status": status, "path": path})
    return res


def ls_files(repo: git.Repo, *args, **kwargs) -> list[str]:
    """Get a list of all files tracked by git."""
    output = repo.git.ls_files(*args, **kwargs)
    return [f for f in output.split("\n") if f]


def _resolve_repo_and_ignore_path(
    repo: git.Repo, path: str | PathLike
) -> tuple[git.Repo, str]:
    """Resolve which repo should own ignore rules for ``path``."""
    # Normalize target path to absolute from the current repo root.
    repo_root = Path(repo.working_dir).resolve()
    path_obj = Path(path)
    if path_obj.is_absolute():
        abs_path = path_obj.resolve()
    else:
        abs_path = (repo_root / path_obj).resolve()
    # If the path is inside a submodule, use that repo and relative path.
    # Listing submodules runs Git, so first look for a checkout to be in.
    in_checkout = any(
        (parent / ".git").exists()
        for parent in abs_path.parents
        if parent != repo_root and parent.is_relative_to(repo_root)
    )
    for submodule in repo.submodules if in_checkout else []:
        submodule_root = (repo_root / submodule.path).resolve()
        if abs_path == submodule_root:
            continue
        if abs_path.is_relative_to(submodule_root):
            sub_repo = submodule.module()
            rel_path = abs_path.relative_to(submodule_root).as_posix()
            return sub_repo, rel_path
    # Fall back to a repo-relative path when possible.
    try:
        rel_path = abs_path.relative_to(repo_root).as_posix()
    except ValueError:
        rel_path = path_obj.as_posix()
    return repo, rel_path


def get_ignored_by_rule(repo: git.Repo, *paths: str) -> list[str]:
    """The given paths an ignore rule matches.

    Unlike ``repo.ignored``, this counts a directory Git already tracks files
    in, whose new files the rule still hides.
    """
    if not paths:
        return []
    try:
        out: str = repo.git.check_ignore("--no-index", "--", *paths)
    except git.GitCommandError:
        return []
    return out.splitlines()


def _get_matching_gitignore_details(
    repo: git.Repo, path: str
) -> tuple[Path | None, str | None]:
    """Return the repo-local gitignore file and pattern matching ``path``."""
    try:
        check_ignore = repo.git.check_ignore("--no-index", "-v", "--", path)
    except git.GitCommandError:
        return None, None
    line = check_ignore.splitlines()[0]
    try:
        source_info, _ = line.split("\t", 1)
        source_path, _, pattern = source_info.rsplit(":", 2)
    except ValueError:
        return None, None
    if not source_path.endswith(".gitignore"):
        return None, pattern
    gitignore_path = (Path(repo.working_dir) / source_path).resolve()
    try:
        gitignore_path.relative_to(Path(repo.working_dir).resolve())
    except ValueError:
        return None, pattern
    return gitignore_path, pattern


def ensure_path_is_ignored(
    repo: git.Repo, path: str | PathLike
) -> None | bool:
    """Ensure that the given path is ignored by Git.

    Returns True if ``.gitignore`` was modified.
    """
    # Resolve whether the ignore rule belongs to this repo or a submodule.
    target_repo, target_path = _resolve_repo_and_ignore_path(repo, path)
    # No-op if Git already ignores this path.
    if target_repo.ignored(target_path):
        return
    # A project in a subdirectory of the repo keeps its rules in its own
    # .gitignore, relative to it, so they go wherever the project goes
    gitignore_dir, entry = target_repo.working_dir, target_path
    if target_repo is repo:
        root = Path(repo.working_dir).resolve()
        cwd = Path.cwd().resolve()
        abs_path = (root / target_path).resolve()
        if (
            cwd != root
            and cwd.is_relative_to(root)
            and abs_path.is_relative_to(cwd)
        ):
            gitignore_dir = str(cwd)
            entry = abs_path.relative_to(cwd).as_posix()
    # Read gitignore first to check if the path is already ignored
    # If not, we don't want to add a line for it since it was added
    # TODO: Add an option to remove cached (`git rm --cached`)
    gitignore_path = os.path.join(gitignore_dir, ".gitignore")
    if os.path.isfile(gitignore_path):
        with open(gitignore_path) as f:
            gitignore_txt = f.read()
        lines = [line for line in gitignore_txt.splitlines() if line]
        if entry in lines:
            # The direct rule exists; also remove any stale negation that
            # follows it, otherwise the negation wins and the path stays
            # unignored.
            negation_variants = [f"!{entry}", f"!/{entry}"]
            stale = [n for n in negation_variants if n in lines]
            if not stale:
                return
            for n in stale:
                lines.remove(n)
            with open(gitignore_path, "w") as f:
                f.write("\n".join(lines))
            return True
        # Remove any stale negations for this path so the ignore rule takes
        # effect cleanly without accumulating contradictory entries.
        negation_variants = [f"!{entry}", f"!/{entry}"]
        stale = [n for n in negation_variants if n in lines]
        if stale:
            for n in stale:
                lines.remove(n)
            lines.append(entry)
            with open(gitignore_path, "w") as f:
                f.write("\n".join(lines))
            return True
    with open(gitignore_path, "a") as f:
        if (
            os.path.isfile(gitignore_path)
            and os.path.getsize(gitignore_path) > 0
        ):
            f.write("\n")
        f.write(f"{entry}\n")
        return True


def ensure_path_is_not_ignored(
    repo: git.Repo, path: str | PathLike, _depth: int = 0
) -> None | bool:
    """Ensure a path is not ignored by Git."""
    # Resolve whether the unignore rule belongs to this repo or a submodule.
    target_repo, target_path = _resolve_repo_and_ignore_path(repo, path)
    # No-op if Git does not ignore this path.
    if not get_ignored_by_rule(target_repo, target_path):
        return
    matching_gitignore_path, matched_pattern = _get_matching_gitignore_details(
        target_repo, target_path
    )
    if matching_gitignore_path is not None:
        gitignore_path = matching_gitignore_path.as_posix()
        path_for_gitignore = (
            (Path(target_repo.working_dir) / target_path)
            .resolve()
            .relative_to(matching_gitignore_path.parent.resolve())
            .as_posix()
        )
    else:
        gitignore_path = os.path.join(target_repo.working_dir, ".gitignore")
        path_for_gitignore = target_path
    if not os.path.isfile(gitignore_path):
        with open(gitignore_path, "w") as f:
            f.write(f"!{path_for_gitignore}\n")
        return True
    with open(gitignore_path) as f:
        gitignore_txt = f.read()
    lines = gitignore_txt.splitlines()
    direct_rule_variants = [path_for_gitignore, f"/{path_for_gitignore}"]
    if matched_pattern is not None and matched_pattern.startswith("/"):
        no_ignore_line = f"!/{path_for_gitignore}"
    else:
        no_ignore_line = f"!{path_for_gitignore}"
    path_parts = Path(path_for_gitignore).parts

    def ancestor_requires_recursive_unignore() -> bool:
        """Return True if any ancestor-level ignore rule would block this path.

        This includes explicit directory ignores (e.g., 'dir/' or '/dir/')
        as well as ancestor-based glob patterns like 'dir/*' or '/dir/*',
        i.e., any rule that would prevent reaching the nested path without
        adding recursive unignore patterns.
        """
        for i in range(1, len(path_parts)):
            ancestor = "/".join(path_parts[:i])
            if (
                ancestor in lines
                or f"/{ancestor}" in lines
                or f"{ancestor}/" in lines
                or f"/{ancestor}/" in lines
                or f"{ancestor}/*" in lines
                or f"/{ancestor}/*" in lines
            ):
                return True
        return False

    if len(path_parts) == 1:
        # Simple (non-nested) path: remove the direct ignore rule, or add a
        # negation if the ignore comes from a glob or other pattern
        direct_rule = next(
            (rule for rule in direct_rule_variants if rule in lines), None
        )
        if direct_rule is not None:
            lines = [
                line for line in lines if line not in direct_rule_variants
            ]
        else:
            # Remove any stale negation and re-append at the end so it takes
            # precedence over any later re-ignore rule
            if no_ignore_line in lines:
                lines.remove(no_ignore_line)
            lines.append(no_ignore_line)
    else:
        # Nested path: only apply recursive un-ignore rules when an ancestor
        # directory is explicitly ignored
        # Otherwise, remove a direct ignore
        # rule for this path or add a simple negation if needed
        removed_direct_rule = False
        direct_rule = next(
            (rule for rule in direct_rule_variants if rule in lines), None
        )
        if direct_rule is not None:
            lines = [
                line for line in lines if line not in direct_rule_variants
            ]
            removed_direct_rule = True
        if ancestor_requires_recursive_unignore():
            # Git will not traverse into a directory excluded by a "dir/"
            # pattern, so a bare "!dir/sub/file" negation has no effect.
            # We need to:
            #   1. Convert any "ancestor/" (or "ancestor") exclude to
            #      "ancestor/*" so git traverses the directory while still
            #      ignoring direct children by default.
            #   2. Add "!ancestor/" rules for intermediate directories.
            #   3. Add "ancestor/*" re-ignore rules for each intermediate dir.
            #   4. Add "!target_path" for the specific file.
            for i in range(1, len(path_parts)):
                ancestor = "/".join(path_parts[:i])
                reignore_glob = f"{ancestor}/*"
                if f"{ancestor}/" in lines:
                    idx = lines.index(f"{ancestor}/")
                    lines[idx] = reignore_glob
                elif f"/{ancestor}/" in lines:
                    idx = lines.index(f"/{ancestor}/")
                    lines[idx] = f"/{ancestor}/*"
                elif ancestor in lines:
                    idx = lines.index(ancestor)
                    lines[idx] = reignore_glob
                elif f"/{ancestor}" in lines:
                    idx = lines.index(f"/{ancestor}")
                    lines[idx] = f"/{ancestor}/*"
                no_ignore_dir = f"!{ancestor}/"
                anchored_no_ignore_dir = f"!/{ancestor}/"
                # The first ancestor does not need an explicit un-ignore once
                # converted to "ancestor/*". Deeper ancestors do.
                if i > 1:
                    # Remove stale entry and re-append so it takes precedence
                    if no_ignore_dir in lines:
                        lines.remove(no_ignore_dir)
                    elif anchored_no_ignore_dir in lines:
                        lines.remove(anchored_no_ignore_dir)
                    lines.append(no_ignore_dir)
                if (
                    reignore_glob not in lines
                    and f"/{ancestor}/*" not in lines
                ):
                    lines.append(reignore_glob)
            # Remove stale negation and re-append at the end so it takes
            # precedence over any later re-ignore rule
            if no_ignore_line in lines:
                lines.remove(no_ignore_line)
            lines.append(no_ignore_line)
        elif not removed_direct_rule:
            # The path may be ignored by a non-directory pattern (e.g., glob);
            # remove stale negation and append at end so it takes precedence
            if no_ignore_line in lines:
                lines.remove(no_ignore_line)
            lines.append(no_ignore_line)
    with open(gitignore_path, "w") as f:
        # Ending in a newline, so a rule appended later stays its own
        f.write("".join(line + "\n" for line in lines))
    # If the path is still ignored after updating this gitignore file (e.g.,
    # because a subdirectory .gitignore also contains a matching rule), fix
    # that file as well. Depth-limit guards against pathological gitignore
    # cycles.
    if get_ignored_by_rule(target_repo, target_path) and _depth < 10:
        ensure_path_is_not_ignored(target_repo, target_path, _depth + 1)
    return True


def get_dirty_gitignores(
    repo: git.Repo, fnames: tuple[str, ...] = (".gitignore",)
) -> dict[str, str]:
    """Each .gitignore, or file named one of ``fnames``, with changes not yet
    committed, relative to the repo root, and what it holds.
    """
    status = repo.git.status(
        "--porcelain",
        "--untracked-files=all",
        "--",
        *[f":(top,glob)**/{fname}" for fname in fnames],
    )
    dirty = {}
    for line in status.splitlines():
        path = line[3:].strip('"')
        if path.rsplit("/", 1)[-1] in fnames:
            fpath = os.path.join(repo.working_dir, path)
            exists = os.path.isfile(fpath)
            dirty[path] = open(fpath).read() if exists else ""
    return dirty


def stage_gitignores(
    repo: git.Repo,
    dirty_before: dict[str, str],
    fnames: tuple[str, ...] = (".gitignore",),
) -> list[str]:
    """Stage each .gitignore, or file named one of ``fnames``, changed since
    ``dirty_before`` was taken with ``get_dirty_gitignores``.

    One that already had changes isn't staged, since that would commit
    them too, though DVC may have staged it already if it autostages.
    Returns a warning for each that couldn't be staged cleanly.
    """
    messages = []
    for gitignore, text in sorted(get_dirty_gitignores(repo, fnames).items()):
        if gitignore in dirty_before:
            if text == dirty_before[gitignore]:
                continue
            if repo.git.diff("--name-only", "--", gitignore).strip():
                messages.append(
                    f"{gitignore} already had changes, so the rules added "
                    "to it aren't staged; stage it when it's ready"
                )
            else:
                messages.append(
                    f"{gitignore} already had changes, which DVC staged "
                    "with the rules added to it; check them before committing"
                )
            continue
        try:
            repo.git.add("-A", "--", gitignore)
        except git.GitCommandError:
            messages.append(f"Couldn't stage {gitignore}")
    return messages


def ensure_dvc_pointer_is_not_ignored(repo, path: str) -> None:
    """Ensure the .dvc pointer for ``path`` will not be Git-ignored.

    A broad pattern in a ``.gitignore`` (e.g. ``*.pdf*``) can also match the
    ``<path>.dvc`` pointer DVC commits to Git, causing ``dvc add`` to fail with
    "bad DVC file name ... is git-ignored". This appends a ``!*.dvc`` negation
    to the ``.gitignore`` in the pointer's own directory (which wins under Git
    precedence) so pointers stay tracked. Idempotent.
    """
    path = path.replace("\\", "/").rstrip("/")
    pointer = path + ".dvc"
    if pointer not in repo.ignored(pointer):
        return
    pointer_dir = os.path.dirname(pointer)
    gitignore_path = os.path.join(repo.working_dir, pointer_dir, ".gitignore")
    exception = "!*.dvc"
    existing_lines = []
    if os.path.isfile(gitignore_path):
        with open(gitignore_path, "r", encoding="utf-8") as f:
            existing_lines = f.read().splitlines()
    if exception in existing_lines:
        return  # Already present
    os.makedirs(os.path.dirname(gitignore_path), exist_ok=True)
    with open(gitignore_path, "a", encoding="utf-8") as f:
        if existing_lines and existing_lines[-1] != "":
            f.write("\n")
        f.write(exception + "\n")


def get_filter_driver(repo: git.Repo, path: str | PathLike) -> str | None:
    """The name of the clean/smudge filter Git applies to ``path``, if any.

    Asks Git rather than reading attributes files, since a filter can be
    declared in any of several places with different precedence---most
    relevantly ``$GIT_DIR/info/attributes``, where ``nbstripout --install``
    puts it, which is per-clone and never committed.
    """
    path = Path(path).as_posix()
    try:
        # -z gives NUL-separated <path> <attr> <value> triples, so a path
        # containing ": " can't be mistaken for a field separator.
        out = repo.git.check_attr("-z", "filter", "--", path)
    except git.GitCommandError as e:
        warnings.warn(
            f"Failed to check Git attributes for {path}: {e}", stacklevel=2
        )
        return None
    fields = out.split("\0")
    if len(fields) < 3:
        return None
    value = fields[2]
    # Git reports these two when no driver applies; anything else names one.
    if value in ("unspecified", "unset"):
        return None
    return value


def get_checkout_newline(path: str | PathLike) -> str | None:
    """Return the line ending Git checks ``path`` out with, if it sets one.

    Follows Git's precedence: the ``eol`` attribute, then ``core.autocrlf``,
    then ``core.eol`` for files marked as text. Writing a tracked file with
    this ending keeps its bytes, and so its hash as a DVC dependency, the same
    as a fresh checkout's.

    Parameters
    ----------
    path : str or PathLike
        The file, which needn't exist yet.

    Returns
    -------
    str or None
        ``"\\n"`` or ``"\\r\\n"``, or ``None`` when ``path`` isn't in a Git
        repo or Git leaves its line endings alone, so passing this as
        ``open``'s ``newline`` keeps the platform default.
    """
    abs_path = os.path.abspath(path)
    try:
        repo = get_repo(os.path.dirname(abs_path))
        rel_path = os.path.relpath(abs_path, str(repo.working_tree_dir))
        out = repo.git.check_attr(
            "-z", "text", "eol", "--", Path(rel_path).as_posix()
        )
    except (git.GitError, ValueError):
        # Not in a repo, Git isn't installed, or on another drive
        return None
    # -z gives NUL-separated <path> <attr> <value> triples
    fields = out.split("\0")
    attrs = {
        fields[i + 1]: fields[i + 2] for i in range(0, len(fields) - 2, 3)
    }
    text = attrs.get("text", "unspecified")
    eol = attrs.get("eol", "unspecified")
    if text == "unset":
        return None
    if eol in ("lf", "crlf"):
        return "\n" if eol == "lf" else "\r\n"
    try:
        config_out = repo.git.config("--get-regexp", r"^core\.(autocrlf|eol)$")
    except git.GitCommandError:
        # Neither is set
        config_out = ""
    # Later lines come from more specific config files, so they win
    config = dict(
        line.lower().split(maxsplit=1)
        for line in config_out.splitlines()
        if " " in line
    )
    autocrlf = config.get("core.autocrlf", "false")
    if autocrlf in ("true", "yes", "on", "1"):
        return "\r\n"
    if autocrlf == "input":
        return "\n"
    # Without core.autocrlf, Git only converts files marked as text
    if text == "unspecified":
        return None
    core_eol = config.get("core.eol", "native")
    if core_eol in ("lf", "crlf"):
        return "\n" if core_eol == "lf" else "\r\n"
    return os.linesep


def ensure_path_is_not_filtered(
    repo: git.Repo, path: str | PathLike
) -> bool | None:
    """Ensure Git stores ``path`` byte-for-byte, applying no clean filter.

    A clean filter rewrites content on its way into Git while leaving the
    working tree alone, and Git compares the filtered forms, so the committed
    bytes can differ from the file on disk with nothing showing up as
    modified. For a pipeline output that is fatal: DVC hashes the working
    tree file, so anything reading the repository instead---the Calkit hub,
    a fresh clone, a collaborator---sees a hash that disagrees with
    ``dvc.lock`` and reports the stage stale forever. ``nbstripout`` does
    exactly this to notebooks.

    The exemption is written to ``$GIT_DIR/info/attributes`` because that
    file outranks every other source of attributes, including the
    ``.gitattributes`` and the ``$GIT_DIR/info/attributes`` line
    ``nbstripout --install`` writes. Returns True if a rule was added, None
    if the path was already unfiltered.
    """
    path = Path(path).as_posix()
    if get_filter_driver(repo, path) is None:
        return
    attributes_path = os.path.join(repo.git_dir, "info", "attributes")
    # Quoted only when it has to be: an unquoted pattern is what a reader
    # expects, and Git only needs the quotes for whitespace.
    pattern = f'"{path}"' if any(c.isspace() for c in path) else path
    # ``-filter`` unsets the attribute rather than leaving it unspecified, so
    # no lower-precedence rule can put a driver back.
    rule = f"{pattern} -filter"
    existing_lines = []
    if os.path.isfile(attributes_path):
        with open(attributes_path, "r", encoding="utf-8") as f:
            existing_lines = f.read().splitlines()
    # Within one attributes file the last matching line wins, so the rule goes
    # at the end. If it's already in there, a filter still applying means
    # something was appended after it -- another `nbstripout --install`, most
    # likely -- and moving ours back to the end is what fixes that. Dropping
    # the old copy first keeps the file from growing a duplicate each time.
    lines = [line for line in existing_lines if line != rule]
    if CALKIT_ATTRIBUTES_COMMENT not in lines:
        lines.append(CALKIT_ATTRIBUTES_COMMENT)
    lines.append(rule)
    os.makedirs(os.path.dirname(attributes_path), exist_ok=True)
    with open(attributes_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    # Nothing higher-precedence than this file should exist, but a filter that
    # survives the rewrite would otherwise strip content silently on the next
    # commit, so say so rather than reporting success.
    if get_filter_driver(repo, path) is not None:
        warnings.warn(
            f"{path} is still filtered by Git despite an exemption in "
            f"{attributes_path}",
            stacklevel=2,
        )
        return
    # The rule alone doesn't fix what's already committed: Git trusts the
    # index's cached stat info, so an unchanged file is never re-read and the
    # filtered blob stays. Renormalizing re-hashes it through the new
    # attributes, staging the real content so the next commit repairs the
    # repository rather than waiting for the stage to run again.
    if ls_files(repo, "--", path):
        try:
            repo.git.add("--renormalize", "--", path)
        except git.GitCommandError as e:
            warnings.warn(
                f"Failed to renormalize {path} after unfiltering it: {e}",
                stacklevel=2,
            )
    return True


_warned_refs: set[str] = set()


def read_at_ref(repo: git.Repo, ref: str, path: str) -> bytes | None:
    """``path``'s contents at ``ref``, or None if Git doesn't hold it there.

    Read from the object database rather than with ``git show``, which
    strips a trailing newline, so the bytes hash to something the file
    never had.
    """
    try:
        return repo.commit(ref).tree[path].data_stream.read()
    except Exception:
        return None


def resolve_ref(repo: git.Repo, ref: str) -> str | None:
    """Return the commit a revision points at, fetching if it isn't here.

    A CI checkout is usually shallow and often has only the branch being
    built, so comparing against another revision fails on a repo that
    looks fine otherwise. Rather than asking every workflow to set
    fetch-depth, get what's missing when it turns out to be missing: the
    revision itself, then the history behind it.

    Returns None if it still can't be resolved, which means the revision
    doesn't exist rather than isn't here yet.
    """

    def rev_parse(name: str) -> str | None:
        try:
            return str(repo.git.rev_parse("--verify", "--quiet", name)).strip()
        except Exception:
            return None

    def warn_once(message: str) -> None:
        # A ref is resolved several times as a pipeline compiles
        from calkit.cli import warn

        if message not in _warned_refs:
            _warned_refs.add(message)
            warn(message, err=True)

    def is_ancestor(older: str, newer: str) -> bool:
        try:
            repo.git.merge_base("--is-ancestor", older, newer)
        except Exception:
            return False
        return True

    def parse() -> str | None:
        local = rev_parse(f"refs/heads/{ref}")
        if local is not None:
            # A local branch means what it means everywhere else here, even
            # if its remote has moved on, but that's worth knowing, since
            # a comparison elsewhere would see something different
            upstream = rev_parse(f"{ref}@{{upstream}}") or rev_parse(
                f"refs/remotes/origin/{ref}"
            )
            if upstream is not None and upstream != local:
                if is_ancestor(local, upstream):
                    warn_once(
                        f"Local branch '{ref}' is behind its remote, which "
                        f"is at {upstream[:7]}; update it with "
                        f"'git branch -f {ref} {upstream[:12]}' to compare "
                        "against that"
                    )
                elif not is_ancestor(upstream, local):
                    warn_once(
                        f"Local branch '{ref}' has diverged from its "
                        "remote, so a comparison against it elsewhere "
                        "would differ; reconcile and push it"
                    )
            return local
        # A clone that fetched only one branch has the others solely as
        # remote-tracking refs, if at all
        for name in [ref] + [f"{remote.name}/{ref}" for remote in remotes]:
            sha = rev_parse(name)
            if sha:
                return sha
        return None

    # Origin first, since that's where a clone came from
    remotes = sorted(repo.remotes, key=lambda remote: remote.name != "origin")
    sha = parse()
    if sha is not None:
        return sha
    # Anything that isn't a plain revision name is not worth handing to
    # git, if only to keep a leading dash from being read as an option
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", ref):
        return None
    try:
        if re.fullmatch(r"[0-9a-f]{7,40}", ref):
            repo.git.fetch("origin", ref)
        else:
            # Into the tracking ref, so it's there by name afterwards
            repo.git.fetch("origin", f"{ref}:refs/remotes/origin/{ref}")
    except Exception:
        pass
    sha = parse()
    if sha is not None:
        return sha
    try:
        shallow = str(repo.git.rev_parse("--is-shallow-repository")).strip()
    except Exception:
        shallow = "false"
    if shallow != "true":
        return None
    warnings.warn(f"Fetching full history to compare against {ref}")
    try:
        repo.git.fetch("--unshallow", "--tags", "origin")
    except Exception as e:
        warnings.warn(f"Failed to fetch history: {e}")
        return None
    return parse()


# Where Git looks up helpers for GitHub over HTTPS
GITHUB_CREDENTIAL_KEY = "credential.https://github.com.helper"


def get_github_credential_config() -> list[tuple[str, str]]:
    """The Git config that gets GitHub credentials from the hub, for
    ``git -c`` or a repo's own config.

    An empty helper comes first, which drops the user's own for GitHub,
    since one that stored the hub's token, e.g., osxkeychain, would hand it
    back after it expired.
    """
    import shlex
    import shutil
    import sys

    from calkit.core import get_calkit_cmd

    exe = shutil.which("calkit")
    cmd = [exe] if exe else get_calkit_cmd()
    if sys.platform == "win32":
        # Git runs helpers with its own sh, which reads backslashes as escapes
        cmd = [c.replace("\\", "/") for c in cmd]
    helper = "!" + shlex.join([*cmd, "hub", "git-credential"])
    return [(GITHUB_CREDENTIAL_KEY, ""), (GITHUB_CREDENTIAL_KEY, helper)]


def has_own_github_helper() -> bool:
    """Whether the user set up Git credentials for GitHub themselves, in
    their own Git config, e.g., with ``gh auth setup-git``, rather than with
    a helper their system came with, e.g., macOS's osxkeychain.
    """
    import subprocess

    try:
        out = subprocess.run(
            [
                "git",
                "config",
                "--global",
                # Which --global turns off, e.g., for a helper set up in a
                # file it includes
                "--includes",
                "--get-urlmatch",
                "credential.helper",
                "https://github.com",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(out.strip())


def get_github_credential_args() -> list[str]:
    """``git -c`` options for ``get_github_credential_config``, e.g., for a
    clone, which has no repo config yet, or none if the user has their own,
    as for ``configure_github_credentials``.
    """
    if has_own_github_helper():
        return []
    args = []
    for key, value in get_github_credential_config():
        args += ["-c", f"{key}={value}"]
    return args


def configure_github_credentials(repo: git.Repo) -> bool:
    """Have Git get GitHub credentials for a repo from the hub, so pushing
    and pulling over HTTPS work without signing in to GitHub on this
    machine, e.g., from the browser extension, which has no terminal to ask
    in, unless the user set up their own, which are kept.

    Returns whether it did.
    """
    if has_own_github_helper():
        return False
    with repo.config_writer("repository") as writer:
        # Dropping any there first, so running it again doesn't add more
        if writer.has_option('credential "https://github.com"', "helper"):
            writer.remove_option('credential "https://github.com"', "helper")
    for key, value in get_github_credential_config():
        repo.git.config("--local", "--add", key, value)
    return True


def configure_identity(repo: git.Repo) -> dict[str, str]:
    """Set Git's name and email for commits in a repo from the user's hub
    account, for any Git has none of, e.g., on a new machine, where
    committing would fail, or on macOS, be done as the user at this
    machine's hostname, which GitHub can't link to anyone.

    Returns what was set, by key.
    """
    import calkit

    def get_value(key: str) -> str | None:
        try:
            return str(repo.git.config("--get", key)).strip() or None
        except git.GitCommandError:
            return None

    missing = [k for k in ("user.name", "user.email") if not get_value(k)]
    if not missing:
        return {}
    try:
        user = calkit.hub.get("/user", allow_login=False, max_retries=2)
    except Exception:
        return {}
    github_name = user.get("github_username")
    values = {
        "user.name": user.get("full_name") or github_name,
        "user.email": user.get("email")
        or (
            f"{github_name}@users.noreply.github.com" if github_name else None
        ),
    }
    configured = {}
    with repo.config_writer("repository") as writer:
        for key in missing:
            if values[key]:
                section, option = key.split(".")
                writer.set_value(section, option, values[key])
                configured[key] = values[key]
    return configured


# A remote written scp-style, e.g., git@github.com:owner/repo.git
_SCP_REMOTE_RE = re.compile(
    r"^(?:[\w.-]+@)?(?P<host>[\w.-]+):(?!//)(?P<path>.+)$"
)


def get_web_file_url(
    remote_url: str, commit_sha: str, path: str
) -> str | None:
    """A link to a file at a commit on the host a Git remote is on, for
    GitHub and GitLab, which lay their links out differently, or None for
    any other, e.g., a folder on this machine.

    The host is the remote's own, so a self-hosted GitLab works too, and
    credentials in the URL are dropped. ``path`` is relative to the repo.
    """
    from urllib.parse import quote, urlsplit

    remote_url = remote_url.strip()
    m = _SCP_REMOTE_RE.match(remote_url)
    # Over HTTPS, unless the remote is plain HTTP, e.g., a host on a
    # private network
    scheme = "https"
    if m is not None and "/" not in m.group("host"):
        host, repo_path = m.group("host"), m.group("path")
    else:
        parts = urlsplit(remote_url)
        if parts.scheme not in ("https", "http", "ssh", "git"):
            return None
        host, repo_path = parts.hostname or "", parts.path
        if parts.scheme == "http":
            scheme = "http"
        # A web server's port, but not SSH's
        if parts.scheme in ("https", "http") and host and parts.port:
            host += f":{parts.port}"
    repo_path = repo_path.strip("/").removesuffix(".git")
    if not host or not repo_path or not commit_sha:
        return None
    file_path = quote(Path(path).as_posix().lstrip("/"))
    if "github" in host.lower():
        return f"{scheme}://{host}/{repo_path}/blob/{commit_sha}/{file_path}"
    if "gitlab" in host.lower():
        return f"{scheme}://{host}/{repo_path}/-/blob/{commit_sha}/{file_path}"
    return None


# Hosts that serve every repo over both HTTPS and SSH at the same path, so
# a URL for one can be recorded in either form without changing what it
# names
FORGE_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org")


def get_url_forms(url: str) -> dict[str, str] | None:
    """The HTTPS and SSH forms of a remote's URL, by ``https`` and ``ssh``,
    or None if it can only be written one way, e.g., a folder on this
    machine, or an SSH URL with a user other than ``git`` or a port.

    Any host is taken to serve both at the same path, as forges do, e.g.,
    ``git@host:owner/repo.git`` and ``https://host/owner/repo.git``.
    Credentials in an HTTPS URL are dropped.
    """
    from urllib.parse import urlsplit

    url = url.strip()
    m = _SCP_REMOTE_RE.match(url)
    if m is not None and "/" not in m.group("host") and "://" not in url:
        if not url.startswith("git@") or m.group("path").startswith("/"):
            return None
        host, path = m.group("host"), m.group("path")
    else:
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            return None
        if parts.scheme not in ("https", "ssh") or port is not None:
            return None
        if parts.scheme == "ssh" and parts.username != "git":
            return None
        host, path = parts.hostname or "", parts.path.lstrip("/")
    # A host with no dot is an SSH alias or a machine on this network
    if "." not in host or not path.strip("/"):
        return None
    return {"https": f"https://{host}/{path}", "ssh": f"git@{host}:{path}"}


def get_canonical_url(url: str) -> str:
    """A remote's URL as it's recorded, which is its HTTPS form for a forge
    that serves every repo both ways, so the record doesn't say how whoever
    made it signs in; anything else unchanged.
    """
    forms = get_url_forms(url)
    if forms is None:
        return url
    host = forms["https"].removeprefix("https://").split("/", 1)[0]
    return forms["https"] if host.lower() in FORGE_HOSTS else url.strip()


def same_repo(url: str, other_url: str) -> bool:
    """Whether two remote URLs name the same repo, however each is written,
    e.g., over SSH and over HTTPS.
    """

    def get_key(url: str) -> str:
        forms = get_url_forms(url)
        if forms is None:
            return url.strip()
        host, _, path = forms["https"].removeprefix("https://").partition("/")
        return f"{host.lower()}/{path.rstrip('/').removesuffix('.git')}"

    return get_key(url) == get_key(other_url)


# Which form of each repo's URL worked on this machine, by its HTTPS form
_reachable_urls: dict[str, str] = {}


def get_reachable_url(url: str, wdir: str | None = None) -> str | None:
    """The form of a remote's URL that Git can read on this machine without
    asking for anything, e.g., its SSH form where only an SSH key is set
    up, or None if neither form can be read that way. A URL that can only
    be written one way is returned as it is, without being tried.

    A record of where something came from is shared, but how each person
    signs in isn't, so the form is chosen for whoever runs the command.
    The one the project's own ``origin`` uses is tried first if it's on the
    same host, then the one given. ``wdir`` is the project's directory,
    whose Git config is used, e.g., for a credential helper.
    """
    import subprocess

    url = url.strip()
    forms = get_url_forms(url)
    if forms is None:
        return url
    if forms["https"] in _reachable_urls:
        return _reachable_urls[forms["https"]]
    given = "https" if url.startswith("https://") else "ssh"
    candidates = [url, forms["ssh" if given == "https" else "https"]]
    try:
        origin = get_repo(wdir).remote().url.strip()
    except Exception:
        origin = ""
    origin_forms = get_url_forms(origin)
    if origin_forms is not None:
        origin_given = "https" if origin.startswith("https://") else "ssh"
        same_host = (
            origin_forms["https"].split("/")[2].lower()
            == forms["https"].split("/")[2].lower()
        )
        if same_host and origin_given != given:
            candidates.reverse()
    env = os.environ | {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    # Nothing is asked for a key's passphrase or to trust a host, either
    env.setdefault(
        "GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=10"
    )
    for candidate in candidates:
        try:
            p = subprocess.run(
                ["git", "ls-remote", candidate, "HEAD"],
                cwd=wdir,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if p.returncode == 0:
            _reachable_urls[forms["https"]] = candidate
            return candidate
    return None

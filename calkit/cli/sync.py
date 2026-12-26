"""CLI for syncing."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Callable

import typer
from typing_extensions import Annotated

import calkit
from calkit.cli import AliasGroup, raise_error, warn
from calkit.cli.update import update_app

if TYPE_CHECKING:
    from calkit.models.core import GoogleDocsSync


class SyncGroup(AliasGroup):
    """Syncs everything if no system is named, or the paths given."""

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        # Completing what's being typed, which may be a system
        if ctx.resilient_parsing:
            return super().parse_args(ctx, args)
        named = next((a for a in args if not a.startswith("-")), None)
        asks_for_help = named is None and "--help" in args
        if not asks_for_help and (
            named is None or self.get_command(ctx, named) is None
        ):
            args = ["all", *args]
        return super().parse_args(ctx, args)


sync_app = typer.Typer(cls=SyncGroup)


@sync_app.command(name="git")
def sync_git(
    no_check_auth: Annotated[bool, typer.Option("--no-check-auth")] = False,
) -> None:
    """Sync the Git repository by pulling and then pushing."""
    from calkit.cli.main.core import pull, push

    try:
        repo = calkit.git.get_repo()
    except Exception:
        raise_error("No Git repository found. Run 'git init' first.")
    if not repo.remotes:
        raise_error(
            "No Git remotes configured. Add a remote with "
            "'git remote add <name> <url>'."
        )
    pull(no_dvc=True, no_check_auth=no_check_auth)
    push(no_dvc=True, no_check_auth=no_check_auth)


@sync_app.command(name="dvc")
def sync_dvc(
    no_check_auth: Annotated[bool, typer.Option("--no-check-auth")] = False,
) -> None:
    """Sync the DVC repository by pulling and then pushing."""
    from dvc.exceptions import NotDvcRepoError

    from calkit.cli.main.core import pull, push

    try:
        calkit.dvc.get_dvc_repo()
    except NotDvcRepoError:
        raise_error("No DVC repository found. Run 'calkit init' first.")
    except Exception as e:
        raise_error(f"Failed to open DVC repo: {e.__class__.__name__}: {e}")
    if not calkit.dvc.get_remotes():
        raise_error(
            "No DVC remotes configured. Add a remote with "
            "'dvc remote add <name> <url>'."
        )
    pull(no_git=True, no_check_auth=no_check_auth)
    push(no_git=True, no_check_auth=no_check_auth)


def _get_repo_with_remote() -> Any:
    """The project's Git repo, if it's one with somewhere to push to."""
    try:
        repo = calkit.git.get_repo()
    except Exception:
        return None
    return repo if repo.remotes else None


def _find_other_project() -> str | None:
    """The folder of the project this is a folder of, if it's not one."""
    if os.path.isfile("calkit.yaml"):
        return None
    try:
        top = str(calkit.git.get_repo().working_dir)
    except Exception:
        return None
    folder = os.path.realpath(".")
    while folder != os.path.realpath(top):
        folder = os.path.dirname(folder)
        if os.path.isfile(os.path.join(folder, "calkit.yaml")):
            return folder
    return None


def _has_dvc_remote() -> bool:
    from dvc.exceptions import NotDvcRepoError

    try:
        calkit.dvc.get_dvc_repo()
    except NotDvcRepoError:
        return False
    return bool(calkit.dvc.get_remotes())


@sync_app.command(name="all")
def sync_all(
    paths: Annotated[
        list[str] | None,
        typer.Argument(
            help="Files or folders to sync, from 'syncs' or "
            "'overleaf_sync' in calkit.yaml. Defaults to everything.",
        ),
    ] = None,
    no_commit: Annotated[
        bool,
        typer.Option(
            "--no-commit",
            help="Don't commit edits, or pull or push the project.",
        ),
    ] = False,
    allow_stale: Annotated[
        bool,
        typer.Option(
            "--allow-stale",
            help="Send documents even if they show out-of-date results.",
        ),
    ] = False,
    any_branch: Annotated[
        bool,
        typer.Option(
            "--any-branch",
            help="Sync documents even if the current branch is missing "
            "commits from the default branch.",
        ),
    ] = False,
) -> None:
    """Sync everything that can be edited in more than one place, as
    'calkit sync' does on its own, or only the paths given.

    Commits edits to synced files, pulls from Git and DVC, merges in edits
    made in Google Docs and Overleaf and sends the project's, then pushes to
    Git and DVC. What isn't set up is skipped. Results aren't updated, so a
    document that shows out-of-date ones isn't sent, but a paper changed on
    Overleaf is rebuilt. Imports aren't updated.
    """
    import posixpath

    from git.exc import InvalidGitRepositoryError

    import calkit.merge
    from calkit.cli.main.core import pull, push
    from calkit.cli.overleaf import sync as sync_overleaf
    from calkit.syncs import (
        APPS,
        SyncError,
        get_sync_paths,
        get_syncs,
        get_untracked_images,
        has_conflict_markers,
        sync_google_doc,
        track_images,
    )

    failures: list[str] = []
    with_dvc = False

    def attempt(name: str, func: Callable[[], Any]) -> Any:
        """Do one thing, so another can go on if it fails."""
        try:
            return func()
        except typer.Exit as e:
            # Which has said why
            if e.exit_code:
                failures.append(name)
        except Exception as e:
            typer.echo(f"Failed to sync {name}: {e}", err=True)
            failures.append(name)
        return None

    def commit(changed: list[str], message: str) -> None:
        nonlocal with_dvc
        existing = [p for p in changed if os.path.exists(p)]
        git.add(["-f", "--", *existing])
        if git.diff("--staged", "--name-only", "--", *existing):
            git.commit(["-m", message, "--", *existing])
        # What it points to has to be pushed along with it
        if any(p.endswith(".dvc") for p in existing):
            with_dvc = with_dvc or _has_dvc_remote()

    def commit_edits(sync: GoogleDocsSync) -> None:
        images = get_untracked_images(sync.path, ck_info)
        if images or git.status("--porcelain", "--", sync.path):
            typer.echo(f"Committing edits to {sync.path}")
            commit([sync.path, *track_images(images)], f"Update {sync.path}")

    project_dir = _find_other_project()
    if project_dir is not None:
        raise_error(
            f"This isn't the project's folder; change to {project_dir} to "
            "sync it"
        )
    try:
        syncs = get_syncs(calkit.load_calkit_info())
        folders = list(calkit.overleaf.get_sync_info(fix_legacy=False))
    except (SyncError, ValueError) as e:
        raise_error(str(e))
    if paths:
        wanted = {
            posixpath.normpath(p.replace(os.sep, "/")).rstrip("/")
            for p in paths
        }
        syncs = [s for s in syncs if s.path in wanted]
        # A publication's folder can be given as a file in it
        folders = [
            f
            for f in folders
            if wanted & {f, *(p for p in wanted if posixpath.dirname(p) == f)}
        ]
        for path in sorted(wanted):
            if path not in {s.path for s in syncs} and not any(
                path == f or posixpath.dirname(path) == f for f in folders
            ):
                raise_error(
                    f"'{path}' isn't synced with anything; see "
                    "'calkit status -c syncs'"
                )
    try:
        repo = calkit.git.get_repo()
    except InvalidGitRepositoryError:
        raise_error("This isn't a Git repo; run 'git init' first")
    git = calkit.git.get_git()
    with_remote = None if no_commit else _get_repo_with_remote()
    has_upstream = False
    # Said before anything is changed
    if not no_commit:
        operation = calkit.merge.get_operation(repo)
        if operation is not None:
            raise_error(
                f"A Git {operation[0]} is in progress; finish it, then sync"
            )
    if with_remote is not None:
        try:
            has_upstream = bool(with_remote.active_branch.tracking_branch())
        except TypeError:
            raise_error("Check out a branch to sync")
    # One file's sync only needs what's in Git
    with_dvc = not paths and not no_commit and _has_dvc_remote()
    ck_info = calkit.load_calkit_info()
    if not no_commit:
        for sync in syncs:
            if os.path.isfile(sync.path) and not has_conflict_markers(
                sync.path
            ):
                attempt(sync.path, lambda: commit_edits(sync))
    # Those whose edits couldn't be, e.g., since a hook found a problem
    skipped = set(failures)
    # What others have synced comes first, so their edits aren't merged twice
    if with_remote is not None:
        if has_upstream:
            typer.echo("Pulling from Git")
            # Nothing else is safe to do without it
            pull(targets=["git"], git_args=[], dvc_args=[])
            syncs = [
                s
                for s in get_syncs(calkit.load_calkit_info())
                if not paths or s.path in wanted
            ]
    if with_dvc:
        typer.echo("Pulling from DVC")
        attempt("DVC", lambda: pull(targets=["dvc"], git_args=[], dvc_args=[]))
    to_sync = [s for s in syncs if s.path not in skipped]
    if to_sync and not any_branch:
        problem = calkit.git.check_branch_is_current(repo)
        if problem:
            typer.echo(
                f"{problem}.\nDocuments have no branches, so syncing from "
                "here can send collaborators a version that's missing work "
                "already on the default branch.\nMerge or rebase first, or "
                "use --any-branch to sync anyway.",
                err=True,
            )
            failures += [s.path for s in to_sync]
            to_sync = []
    ck_info = calkit.load_calkit_info()
    for sync in to_sync:
        app = APPS[sync.kind]
        typer.echo(f"Syncing {sync.path} with {app}")
        res = attempt(
            sync.path,
            lambda: sync_google_doc(sync, ck_info, allow_stale=allow_stale),
        )
        if res is None:
            continue
        for message in res["warnings"]:
            warn(message)
        if res["n_unsent_comments"]:
            warn(
                f"{res['n_unsent_comments']} comment thread(s) in "
                f"{sync.path} have something {app} doesn't, since comments "
                "aren't sent there yet"
            )
        if res["n_conflicts"]:
            warn(
                f"{sync.path} and its document changed the same text in "
                f"{res['n_conflicts']} place(s), so "
                + ("only some edits were" if res["pushed"] else "nothing was")
                + " sent. Keep what should stay between the '<<<<<<<' and '>>>>>>>' marks, "
                "delete the marks, and sync again"
            )
            failures.append(sync.path)
            continue
        done = [
            text
            for text, happened in [
                (f"brought in edits from {app}", res["pulled"]),
                (f"sent edits to {app}", res["pushed"]),
            ]
            if happened
        ]
        typer.echo(
            f"{sync.path}: " + (" and ".join(done) or "already up to date")
        )
        if not no_commit:
            attempt(
                sync.path,
                lambda: commit(
                    [*get_sync_paths(sync), *track_images(res["images"])],
                    f"Sync {sync.path} with {app}",
                ),
            )
    if folders:
        typer.echo("Syncing with Overleaf")
        attempt(
            "Overleaf",
            lambda: sync_overleaf(
                paths=folders if paths else None,
                no_commit=no_commit,
                no_pull=no_commit,
                allow_stale=allow_stale,
                any_branch=any_branch,
            ),
        )
    if with_remote is not None:
        typer.echo("Pushing to Git")
        attempt("Git", lambda: push(targets=["git"], git_args=[], dvc_args=[]))
    if with_dvc:
        typer.echo("Pushing to DVC")
        attempt("DVC", lambda: push(targets=["dvc"], git_args=[], dvc_args=[]))
    if not (syncs or folders or with_remote is not None or with_dvc):
        typer.echo(
            "There's nothing to sync with; add a Git remote, or a Google "
            "Docs document with 'calkit new google-docs-sync'"
        )
    # Exit with an error if any failed so callers can react
    if failures:
        warn(f"Not synced: {', '.join(dict.fromkeys(failures))}")
        raise typer.Exit(1)


def _refresh_import(
    ck_info: dict,
    target: str,
    git_ref: str | None = None,
    force: bool = False,
) -> str:
    """Re-fetch one imported path, updating its entry in ``ck_info``.

    Returns an empty string on success, or a reason it couldn't be done.
    Whether that reason is fatal is the caller's to decide: naming a path
    that can't be refreshed is a failure, while one bad entry in a batch
    shouldn't leave every later import stale.
    """
    from calkit.provenance import (
        check_project_path,
        describe_source,
        find_artifact,
        git_source,
        local_edit,
        read_import_locks,
        write_import_lock,
    )

    problem = check_project_path(target)
    if problem:
        return problem
    found = find_artifact(ck_info, target)
    if found is None:
        return (
            f"nothing recorded at '{target}'; 'calkit import path' is what "
            "records where a file came from"
        )
    kind, entry = found
    imported_from = entry.get("imported_from")
    if imported_from is None:
        return (
            f"'{target}' is recorded in '{kind}' but doesn't say it was "
            "imported, so there is nowhere to refresh it from"
        )
    # A dataset brought in with 'calkit import dataset' is tracked by DVC,
    # and writing over the file would leave its .dvc file describing the
    # old one
    if os.path.isfile(target + ".dvc"):
        return (
            f"'{target}' is tracked by DVC; re-import it with 'calkit "
            "import dataset' to refresh it"
        )
    if git_ref is not None:
        if git_source(imported_from) is None and not imported_from.get(
            "project"
        ):
            return (
                f"'{target}' was not imported from a Git repo or Calkit "
                "project, so there is no ref to follow"
            )
        imported_from["git_ref"] = git_ref
    # A refresh overwrites, so a file edited since it was fetched would
    # lose that work silently. Reported rather than merged: an import is
    # inbound-only, so there is no other side to merge with.
    locks = read_import_locks()
    if not force and local_edit(target, locks.get(target)):
        return (
            f"'{target}' has been edited since it was imported, and "
            "refreshing it would discard that; pass --force to overwrite, "
            "or drop its 'imported_from' if it is now maintained here"
        )
    typer.echo(f"Fetching {describe_source(imported_from)}")
    try:
        entry["imported_from"], lock = calkit.provenance.fetch(
            imported_from, dest_path=target
        )
    except ValueError as e:
        return str(e)
    # An entry written before the split carries its commit in calkit.yaml.
    # Moving it across here is what upgrades the project, so nobody has to
    # run anything to migrate.
    entry["imported_from"].pop("git_rev", None)
    write_import_lock(target, lock)
    return ""


def _commit_refreshed(
    paths: list[str], message: str, nothing_changed: str, no_commit: bool
) -> bool:
    """Stage and commit refreshed imports, reporting whether any changed.

    Scoped to the paths that were refreshed, both to decide whether
    anything changed and to commit. Reading the whole index would call an
    unchanged file updated whenever something else happened to be staged,
    and committing it would sweep that unrelated work into a commit
    claiming to be about these files.
    """
    repo = calkit.git.get_repo()
    repo.git.add(paths)
    if not repo.git.diff("--cached", "--name-only", "--", *paths):
        typer.echo(nothing_changed)
        return False
    if not no_commit:
        typer.echo("Committing changes")
        repo.git.commit(paths + ["-m", message])
    return True


# The first is its old name, which still works, without needing --pull; it
# only goes one way
@sync_app.command(name="import", hidden=True)
@update_app.command(name="import")
def sync_import(
    ctx: typer.Context,
    path: Annotated[
        str | None,
        typer.Argument(
            help="Path of the imported object to refresh. Omit with --all."
        ),
    ] = None,
    pull: Annotated[
        bool,
        typer.Option(
            "--pull", help="Bring in the latest from where it came from."
        ),
    ] = False,
    update_all: Annotated[
        bool,
        typer.Option(
            "--all",
            help=(
                "Refresh every imported object in the project, across all "
                "artifact kinds. Ones that can't be refreshed in place are "
                "reported and skipped."
            ),
        ),
    ] = False,
    git_ref: Annotated[
        str | None,
        typer.Option(
            "--git-ref",
            help=(
                "Branch, tag, or commit to follow from now on, for a file "
                "imported from a Git repo or Calkit project. Recorded, so "
                "later refreshes "
                "keep using it."
            ),
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help=(
                "Overwrite even if the file has been edited since it was "
                "imported."
            ),
        ),
    ] = False,
    no_commit: Annotated[
        bool,
        typer.Option("--no-commit", help="Do not commit changes to repo."),
    ] = False,
) -> None:
    """Pull an imported file from where it came from.

    For a Git source this takes the latest on whatever the entry follows,
    which is its 'ref' if it names one and the repo's default branch
    otherwise, and records the commit it lands on. '--git-ref' changes
    what it follows, from then on and not just this once, so switching to
    a tag pins the import to that tag rather than quietly reverting to the
    default branch next time.

    This is a one-way copy from the source, not a merge. An import records
    that a file came from somewhere else, so a local edit that survived a
    refresh would make the entry a lie about what is on disk -- but losing
    that edit silently would be worse, so a file that differs from what was
    last fetched is reported and left alone until '--force' says otherwise.
    The checksum recorded in '.calkit/imports.json' is what makes the edit
    visible.

    What the fetch resolves to -- the commit, the checksum, the time -- is
    written to '.calkit/imports.json' rather than to 'calkit.yaml', which
    keeps only what a person declared. To pin an import, write the commit
    hash as its 'ref'. An entry written before that split carries its
    'git_rev' in 'calkit.yaml'; refreshing it moves that across, so nothing has
    to be migrated by hand.

    With '--all', every imported object is refreshed instead, whichever
    list it was recorded in, and they are committed together. One that
    can't be refreshed in place -- a dataset tracked by DVC, or a record
    named only by a DOI -- is reported and skipped rather than stopping
    the rest, and so is one whose source can't be reached, since a repo
    being down shouldn't leave every other import stale. Naming a single
    object that can't be refreshed is still an error, since that is what
    was asked for. With '--all' the command exits non-zero if anything was
    skipped.

    Only imported paths for now, since that is the only kind of object an
    import records. An imported environment has no path of its own, so
    when 'calkit import environment' is finished this is where refreshing
    it belongs.
    """
    from calkit.provenance import (
        IMPORT_LOCK_FPATH,
        get_artifact_types_with_imports,
    )

    called_as_update = ctx.parent and ctx.parent.info_name == "update"
    if called_as_update and not pull:
        raise_error("Use --pull to bring in the latest version")
    if update_all and path is not None:
        raise_error("Give a path or --all, not both")
    if not update_all and path is None:
        raise_error("Give a path to refresh, or --all to refresh every one")
    if update_all and git_ref is not None:
        # One ref can't mean the same thing in several repos
        raise_error(
            "--git-ref names a ref in one repo, so it can't be combined "
            "with --all; refresh that object on its own"
        )
    ck_info = calkit.load_calkit_info()
    if not update_all:
        problem = _refresh_import(
            ck_info, str(path), git_ref=git_ref, force=force
        )
        if problem:
            raise_error(problem[0].upper() + problem[1:])
        calkit.save_calkit_info(ck_info)
        if _commit_refreshed(
            paths=[str(path), "calkit.yaml", IMPORT_LOCK_FPATH],
            message=f"Update {path} from its source",
            nothing_changed=f"{path} is already up-to-date",
            no_commit=no_commit,
        ):
            typer.echo(f"Updated {path}")
        return
    targets = [
        entry["path"]
        for kind in get_artifact_types_with_imports()
        for entry in ck_info.get(kind, []) or []
        if isinstance(entry, dict)
        and entry.get("path")
        and entry.get("imported_from")
    ]
    if not targets:
        typer.echo("No imported objects found")
        return
    refreshed: list[str] = []
    skipped: list[str] = []
    for target in targets:
        problem = _refresh_import(ck_info, target, force=force)
        if problem:
            skipped.append(f"{target}: {problem}")
            continue
        refreshed.append(target)
    n = len(refreshed)
    # Nothing fetched means nothing to record or commit. The lock file may
    # not even exist -- a project whose only imports are a DVC dataset or
    # a DOI never writes one -- and staging it would fail before these
    # diagnostics got a chance to print.
    if refreshed:
        calkit.save_calkit_info(ck_info)
        changed = _commit_refreshed(
            paths=refreshed + ["calkit.yaml", IMPORT_LOCK_FPATH],
            message=f"Update {n} imported objects from their sources",
            nothing_changed=f"{n} imported objects are already up-to-date",
            no_commit=no_commit,
        )
    else:
        changed = False
    for note in skipped:
        warn(f"Skipped {note}")
    if changed:
        typer.echo(f"Updated {n} imported objects")
    elif not refreshed and skipped:
        typer.echo(f"Nothing refreshed; {len(skipped)} skipped")
    if skipped:
        raise typer.Exit(1)

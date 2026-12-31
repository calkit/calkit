"""Doing a project's expensive reads before anyone asks for them.

Almost everything the project view shows is derived from one commit, and the
derivations are not cheap: a pipeline's stage statuses walk object storage, a
file history parses every revision of ``dvc.lock``, a figure grid rasterizes
every figure. All of it is cached by content or by commit (see ``app.cache``),
so it only has to happen once--but today the first person to open the page
is the one who waits for it.

A push is the moment that work becomes necessary and the moment nobody is
waiting, so that is when it runs. The job is idempotent and safe to drop: the
worst case is the old behavior, where the first viewer pays.

It runs in a worker process rather than the API's threadpool, because it takes
minutes and the threadpool is what serves requests.
"""

import time
from typing import Any, Callable

from fastapi import HTTPException
from sqlmodel import Session, col, select

from app import cache
from app.core import logger
from app.db import engine
from app.models import Project, User, UserOrgMembership


def warm_project(
    owner_name: str, project_name: str, force: bool = False
) -> dict[str, Any]:
    """Refresh a project's clone and recompute what the project view reads.

    Returns a summary of what ran, for the worker log. Never raises: a warm
    that fails costs a slow page, not a failed request, and the queue should
    not retry forever over a project that is simply broken.
    """
    import app.projects

    started = time.perf_counter()
    done: list[str] = []
    failed: list[str] = []
    with Session(engine) as session:
        project = app.projects.find_project(session, owner_name, project_name)
        if project is None:
            logger.warning(f"Nothing to warm: {owner_name}/{project_name}")
            return {"project": f"{owner_name}/{project_name}", "found": False}
        # The steps below go through the routes, which check access as
        # somebody, so a private project needs a user even when the shared
        # checkout could be read without one. An org account has no user of
        # its own, so warm as one of its members -- any of them can read it.
        user: User | None = None
        if not project.is_public:
            account = project.owner_account
            if account.user_id is not None:
                user = session.exec(
                    select(User).where(User.id == account.user_id)
                ).first()
            elif account.org_id is not None:
                user = session.exec(
                    select(User)
                    .join(
                        UserOrgMembership,
                        UserOrgMembership.user_id == User.id,  # type: ignore[arg-type]
                    )
                    .where(UserOrgMembership.org_id == account.org_id)
                    .order_by(col(UserOrgMembership.role_id).desc())
                ).first()
            if user is None:
                logger.warning(
                    f"No user to warm private {owner_name}/{project_name}"
                )
                return {
                    "project": f"{owner_name}/{project_name}",
                    "private_no_user": True,
                }
        # The clone is what tells us which commit we would be warming, so
        # it happens here rather than as a step: everything after it is
        # derived from that commit and keyed by it, so if the last warm
        # already ran at this commit there is nothing left to do. A push
        # reaches us twice -- once from the CLI and once from GitHub -- and
        # a restart re-queues what is already warm, so this is the common
        # case rather than the unusual one.
        from app.git import get_repo, resolve_commit_sha

        def get_mark(sha: str, folder: str | None) -> str:
            # What was warmed, i.e., the commit, and the folder it was read in
            return f"{sha}:{folder}" if folder else sha

        slug = f"{owner_name}/{project_name}".lower()
        warmed_key = cache.make_key("warmed", slug)
        # The clone below reads with the project's credentials, so whoever
        # it's warmed as has to be able to read it, e.g., a submodule nested
        # in their project, whose repo GitHub may not let them read
        try:
            app.projects.get_project(
                session=session,
                owner_name=owner_name,
                project_name=project_name,
                current_user=user,
                min_access_level="read",
            )
        except HTTPException:
            logger.warning(f"Can't warm {slug}, which it can't read")
            return {"project": slug, "unreadable": True}
        try:
            # Read-only, so this warms the checkout readers land on.
            repo = get_repo(
                project=project,
                user=user,
                session=session,
                ttl=0,
                read_only=True,
            )
            done.append("clone")
            sha = resolve_commit_sha(repo, None)
        except Exception as e:
            logger.warning(
                f"Could not read {slug} to warm it: {type(e).__name__}: {e}"
            )
            return {"project": slug, "failed": ["clone"]}
        # A project can move without its commit changing, once the hub reads
        # where it is now
        folder = project.path
        if (
            not force
            and sha
            and cache.get_json(warmed_key) == get_mark(sha, folder)
        ):
            logger.info(f"{slug} is already warm at {sha[:7]}")
            return {"project": slug, "already_warm_at": sha}
        for label, step in _steps():
            try:
                step(project, user, session)
                done.append(label)
                if label == "repo-projects":
                    folder = project.path
            except Exception as e:
                # One unreadable artifact shouldn't stop the rest.
                logger.warning(
                    f"Warming {label} for {owner_name}/{project_name} "
                    f"failed: {type(e).__name__}: {e}"
                )
                failed.append(label)
                # So the next step can use the session
                session.rollback()
    if sha and not failed:
        # Only when everything worked: a partial warm should be retried, not
        # remembered as done.
        cache.set_json(warmed_key, get_mark(sha, folder))
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    logger.info(
        f"Warmed {owner_name}/{project_name}",
        extra={
            "warm_project": f"{owner_name}/{project_name}",
            "warm_done": done,
            "warm_failed": failed,
            "duration_ms": duration_ms,
        },
    )
    return {
        "project": f"{owner_name}/{project_name}",
        "done": done,
        "failed": failed,
        "duration_ms": duration_ms,
    }


def _steps() -> list[
    tuple[str, Callable[[Project, User | None, Session], None]]
]:
    """The warm steps, in the order the project view needs them.

    Imported lazily and listed here rather than called inline so one failing
    step is reported by name and the rest still run.

    Each step goes through the route the page calls, rather than reaching
    past it, so warming can't drift from what a request actually does. They
    each call ``get_repo`` again, which looks wasteful and measures at 0.4 ms
    once the first step has refreshed the clone: past that it is the TTL fast
    path, which returns the existing checkout without touching the lock or
    the network. For a private project it also re-reads the owner's token,
    which is a query against a row already in the session's identity map and
    only reaches GitHub when the credential is near expiry.
    """
    from app.api.routes.projects import core as routes

    def pipeline(
        project: Project, user: User | None, session: Session
    ) -> None:
        routes.get_project_pipeline(
            owner_name=project.owner_account_name,
            project_name=project.address,
            current_user=user,
            session=session,
            ref=None,
        )

    def figures(project: Project, user: User | None, session: Session) -> None:
        # Every argument is passed, including the ones with defaults: called
        # outside a request, a FastAPI ``Query(...)`` default arrives as the
        # Query object rather than its value, and a Query object is truthy.
        routes.get_project_figures(
            owner_name=project.owner_account_name,
            project_name=project.address,
            current_user=user,
            session=session,
            ref=None,
            limit=20,
            offset=0,
            q=None,
            include_content=False,
            thumbnails=True,
        )

    def references(
        project: Project, user: User | None, session: Session
    ) -> None:
        routes.get_project_references(
            owner_name=project.owner_account_name,
            project_name=project.address,
            current_user=user,
            session=session,
            ref=None,
        )

    def questions(
        project: Project, user: User | None, session: Session
    ) -> None:
        routes.get_project_questions(
            owner_name=project.owner_account_name,
            project_name=project.address,
            current_user=user,
            session=session,
            ref=None,
        )

    def index(project: Project, user: User | None, session: Session) -> None:
        # One of the steps that write rather than warm a cache. It is what
        # lets one query find an artifact across every project, and it runs
        # here so no page load pays for it. Everything a project's own pages
        # show is read from calkit.yaml, so this lagging costs nothing but a
        # stale search result.
        import app.index
        import app.projects
        from app.git import get_repo

        # Same TTL the routes use, so this lands on the fast path rather
        # than refetching the checkout the first step just refreshed.
        repo = get_repo(
            project=project,
            user=user,
            session=session,
            ttl=routes.DEFAULT_REPO_TTL,
            read_only=True,
        )
        app.index.index_project(
            session=session,
            project=project,
            ck_info=app.projects.get_ck_info_from_repo(
                repo, read_only=True, path=project.path
            ),
        )

    def overleaf_links(
        project: Project, user: User | None, session: Session
    ) -> None:
        # Another step that writes: which Overleaf projects this one syncs
        # with, so finding the Calkit projects an Overleaf project is in is
        # one query, rather than reading each project's calkit.yaml when
        # someone asks
        import app.projects
        from app.git import get_repo

        repo = get_repo(
            project=project,
            user=user,
            session=session,
            ttl=routes.DEFAULT_REPO_TTL,
            read_only=True,
        )
        app.projects.record_overleaf_links(
            session=session, project=project, repo=repo
        )

    def repo_projects(
        project: Project, user: User | None, session: Session
    ) -> None:
        # The repo is the source of truth for which projects it holds and
        # what they're called, so the hub's rows are refreshed on each push
        import app.projects
        import app.tasks
        from app.git import get_repo

        repo = get_repo(
            project=project,
            user=user,
            session=session,
            ttl=routes.DEFAULT_REPO_TTL,
            read_only=True,
        )
        result = app.projects.sync_repo_projects(
            session=session, project=project, repo=repo
        )
        owner = project.owner_account_name
        for name in result.added:
            app.tasks.enqueue_warm(owner, name)
        # Any warmed already were read where they aren't anymore. The rest of
        # this one's steps read it where it is now.
        for moved_owner, name in result.moved:
            if (moved_owner, name) != (owner, project.address):
                app.tasks.enqueue_warm(moved_owner, name, force=True)
        if result.lead_name is not None:
            # Only the lead adds projects, and a push from the CLI only
            # warms the project it was made from. The lead can belong to
            # another account, e.g., a collaborator's copy of the repo.
            app.tasks.enqueue_warm(
                result.lead_owner or owner, result.lead_name
            )

    def datasets(
        project: Project, user: User | None, session: Session
    ) -> None:
        routes.get_project_datasets(
            owner_name=project.owner_account_name,
            project_name=project.address,
            current_user=user,
            session=session,
            ref=None,
        )

    def publications(
        project: Project, user: User | None, session: Session
    ) -> None:
        routes.get_project_publications(
            owner_name=project.owner_account_name,
            project_name=project.address,
            current_user=user,
            session=session,
            ref=None,
            include_content=False,
        )

    return [
        # First, since the rest read the project's folder, which it may move
        ("repo-projects", repo_projects),
        ("pipeline", pipeline),
        ("figures", figures),
        ("references", references),
        ("publications", publications),
        ("questions", questions),
        ("index", index),
        ("overleaf-links", overleaf_links),
        ("datasets", datasets),
    ]

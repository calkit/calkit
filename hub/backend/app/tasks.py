"""The work queue.

One job matters here -- warming a project after a push -- and it has two
properties that shape everything: it is idempotent, and only the newest one
per project is worth running. So jobs are keyed by project and a push arriving
while a warm is already queued replaces it rather than piling up behind it.

Backed by the Valkey already in the stack, and consumed by the ``worker``
service rather than by an API process: a warm takes minutes, and the API's
threadpool is what serves requests.

Optional, like the cache: with no ``REDIS_URL`` there is no queue, enqueuing
is a no-op, and the first viewer pays for the work as they did before.
"""

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from app import cache
from app.cache import get_client
from app.config import settings
from app.core import logger

QUEUE_NAME = "warm"
WARM_FUNC = "app.warm.warm_project"
STORAGE_TRANSFER_FUNC = "app.storage.transfer_storage_and_disconnect"
LAST_GITHUB_PUSH_KEY = cache.make_key("last-github-push")
# Long enough for a first clone of a large project plus everything derived
# from it, short enough that a wedged job doesn't hold the worker all day.
JOB_TIMEOUT = 1800
# How long a finished warm is kept, for listing it
RESULT_TTL = 86400
# How long a startup sweep counts as having happened. Long enough to cover a
# rolling deploy and a development server reloading on every save.
STARTUP_WARM_INTERVAL = 900


def get_queue() -> Any:
    """The warm queue, or None when there's nothing to enqueue onto."""
    client = get_client()
    if client is None or not settings.REDIS_URL:
        return None
    try:
        from rq import Queue

        return Queue(QUEUE_NAME, connection=client)
    except Exception as e:
        logger.warning(f"Could not open the work queue: {e}")
        return None


def enqueue_warm(
    owner_name: str, project_name: str, force: bool = False
) -> bool:
    """Queue a warm for one project. True if it was queued.

    The job id is the project, so a burst of pushes coalesces into one
    pending warm instead of one per push.

    ``force`` runs the work even when the project's commit has already been
    warmed, which is what a push of DVC data rather than code needs: the
    commit hasn't moved but what it resolves to has.
    """
    queue = get_queue()
    if queue is None:
        return False
    slug = f"{owner_name}/{project_name}".lower()
    # RQ ids take letters, numbers, underscores and dashes only, so every
    # other character, and the underscore itself, is written as its code
    # point, which keeps, e.g., 'paper~figs' and 'paper-figs' apart
    job_id = "warm-" + re.sub(
        r"[^a-z0-9-]", lambda m: f"_{ord(m.group()):x}_", slug
    )
    try:
        queue.enqueue(
            WARM_FUNC,
            owner_name,
            project_name,
            force,
            job_id=job_id,
            job_timeout=JOB_TIMEOUT,
            # No limit on how long it can wait, since one that expires is
            # dropped without a trace, and one that's late still reads the
            # project as it is by then
            result_ttl=RESULT_TTL,
            # Replace a pending warm for the same project rather than
            # queueing a second one behind it.
            at_front=False,
        )
    except Exception as e:
        logger.warning(f"Could not queue a warm for {slug}: {e}")
        return False
    logger.info(f"Queued a warm for {slug}")
    return True


def get_storage_transfer_status(
    user_id: Any,
) -> tuple[str | None, str | None, str | None, str | None]:
    """Get the status of a user's storage transfer, i.e., ``"running"``,
    ``"failed"``, or None if there isn't one, the error if it failed, and
    the provider it's from, e.g., ``"huggingface"``, and for S3, the
    connection's name.
    """
    client = get_client()
    if client is None or not settings.REDIS_URL:
        return None, None, None, None
    try:
        from rq.exceptions import NoSuchJobError
        from rq.job import Job

        job = Job.fetch(f"storage-transfer-{user_id}", connection=client)
    except NoSuchJobError:
        return None, None, None, None
    except Exception as e:
        logger.warning(f"Could not get storage transfer status: {e}")
        return None, None, None, None
    # Jobs queued before Box was supported only have the user ID
    provider = job.args[1] if len(job.args) > 1 else "huggingface"
    label = job.args[2] if len(job.args) > 2 else "default"
    status = job.get_status()
    if status in ("queued", "started", "deferred", "scheduled"):
        return "running", None, provider, label
    if status == "failed":
        lines = (job.exc_info or "").strip().splitlines()
        return "failed", lines[-1] if lines else None, provider, label
    return None, None, None, None


def enqueue_storage_transfer(
    user_id: str, provider: str, label: str = "default"
) -> bool:
    """Queue moving the storage reached with a user's account on a service,
    e.g., HF, into the hub's own storage, then disconnecting it. True if it
    was queued.

    For S3, ``label`` is the name of the connection.
    """
    queue = get_queue()
    if queue is None:
        return False
    job_id = f"storage-transfer-{user_id}"
    try:
        # A failed transfer is retried as a new job
        from rq.job import Job

        try:
            Job.fetch(job_id, connection=queue.connection).delete()
        except Exception:
            pass
        queue.enqueue(
            STORAGE_TRANSFER_FUNC,
            user_id,
            provider,
            label,
            job_id=job_id,
            # Copying a project's data can take much longer than a warm
            job_timeout=6 * 3600,
        )
    except Exception as e:
        logger.warning(f"Could not queue a storage transfer: {e}")
        return False
    return True


def enqueue_startup_warms(limit: int) -> int:
    """Queue warms for the projects most likely to be opened next.

    A deploy replaces the containers, and with them every in-process cache;
    the shared ones survive, but a release that changes how something is
    computed invalidates those too. Rather than let the next visitor to each
    project discover that, walk the recently-active ones on the way up.

    Ordered by when each project last changed, because a project nobody has
    touched in a year is also one nobody is about to open. Returns how many
    were queued.
    """
    if limit <= 0:
        return 0
    # Every process that starts would otherwise sweep, and in development
    # the app restarts on every file save: without this the queue is never
    # empty and the worker never stops, which makes the whole stack feel
    # slow for the sake of pages nobody asked for. One sweep per interval,
    # whoever gets there first.
    if not cache.claim(cache.make_key("startup-warm"), STARTUP_WARM_INTERVAL):
        logger.info("Skipping startup warms; one ran recently")
        return 0
    from sqlmodel import Session, select

    from app.db import engine
    from app.models import Project

    queued = 0
    try:
        with Session(engine) as session:
            projects = session.exec(
                select(Project)
                .order_by(Project.updated.desc())  # type: ignore[union-attr]
                .limit(limit)
            ).all()
            for project in projects:
                if enqueue_warm(project.owner_account_name, project.address):
                    queued += 1
    except Exception as e:
        # Starting up matters more than starting up warm.
        logger.warning(f"Could not queue startup warms: {e}")
        return queued
    logger.info(f"Queued {queued} warms on startup")
    return queued


class BackgroundJob(BaseModel):
    """A job the worker is running, will run, or ran lately."""

    id: str
    kind: Literal["warm", "storage-transfer", "other"]
    status: Literal["running", "queued", "failed", "finished"]
    # As "owner/name", if it's for one project
    project: str | None = None
    queued: datetime | None = None
    started: datetime | None = None
    ended: datetime | None = None
    # The last line of what it raised, or the steps of a warm that failed
    error: str | None = None


class BackgroundJobs(BaseModel):
    jobs: list[BackgroundJob]
    # Zero if nothing is running them
    n_workers: int
    # When GitHub last said a repo was pushed to; if never, projects are only
    # warmed when pushed with the CLI
    last_github_push: datetime | None = None


def get_jobs(limit: int = 100) -> BackgroundJobs:
    """List the worker's jobs: those running, then waiting in the order
    they'll run, then done, newest first.
    """
    last_push = cache.get_json(LAST_GITHUB_PUSH_KEY)
    queue = get_queue()
    if queue is None:
        return BackgroundJobs(jobs=[], n_workers=0, last_github_push=last_push)
    from rq import Worker
    from rq.job import Job

    # One queued again while it runs is in both, so it's listed as running
    ids: dict[str, Literal["running", "queued", "failed", "finished"]] = {}
    for job_id in queue.started_job_registry.get_job_ids():
        ids.setdefault(job_id, "running")
    for job_id in queue.get_job_ids(length=limit):
        ids.setdefault(job_id, "queued")
    for job_id in queue.failed_job_registry.get_job_ids(
        end=limit - 1, desc=True
    ):
        ids.setdefault(job_id, "failed")
    # Sorted by when each expires, which is a day after it finished for all
    # but a few
    for job_id in queue.finished_job_registry.get_job_ids(
        end=limit - 1, desc=True
    ):
        ids.setdefault(job_id, "finished")
    active: list[BackgroundJob] = []
    done: list[BackgroundJob] = []
    for (job_id, status), job in zip(
        ids.items(), Job.fetch_many(list(ids), connection=queue.connection)
    ):
        if job is None:
            continue
        res = BackgroundJob(
            id=job_id,
            kind="other",
            status=status,
            queued=job.enqueued_at,
            started=job.started_at if status != "queued" else None,
            ended=job.ended_at if status in ["failed", "finished"] else None,
        )
        if job.func_name == WARM_FUNC:
            res.kind = "warm"
            res.project = "/".join(job.args[:2])
        elif job.func_name == STORAGE_TRANSFER_FUNC:
            res.kind = "storage-transfer"
        if status == "failed":
            lines = (job.exc_info or "").strip().splitlines()
            res.error = lines[-1] if lines else None
        elif status == "finished" and res.kind == "warm":
            # A warm never raises, so what went wrong is in what it returned
            result = job.return_value() or {}
            if result.get("failed"):
                res.status = "failed"
                res.error = "Failed: " + ", ".join(result["failed"])
        (active if status in ["running", "queued"] else done).append(res)
    done.sort(
        key=lambda j: j.ended.timestamp() if j.ended else 0, reverse=True
    )
    return BackgroundJobs(
        jobs=(active + done)[:limit],
        n_workers=Worker.count(queue=queue),
        last_github_push=last_push,
    )

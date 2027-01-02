"""Receive anonymous page views, and usage Calkit's clients share.

Page views are counted here rather than in the browser so that nothing has to
be stored on the visitor's device, which is what lets them be collected
without consent. The visitor is identified for the day by a keyed hash of the
request's IP address and user agent, which groups one visitor's views for the
day without being linkable across days; the raw values are never kept.
"""

import hashlib
import hmac
import re
from datetime import date
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    HTTPException,
    Request,
    Response,
)
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from app import cache, mixpanel
from app.config import settings
from app.core import logger, utcnow
from app.models import Project, User

router = APIRouter()

# A batch is what the browser accumulated between flushes, which is bounded on
# that side too; the cap here is what stops a crafted request from fanning out
# into unbounded work. Paths are route templates, so they are short.
MAX_VIEWS_PER_REQUEST = 20
MAX_PATH_LENGTH = 200
MAX_NAME_LENGTH = 100
MAX_BODY_BYTES = 64 * 1024

# The browser sends a batch at most every 15 seconds, so this is far more than
# a real session needs while still bounding what one address can do. The
# endpoint is unauthenticated and fans out into outbound calls, so without
# this a small flood could tie up workers and run up analytics cost.
RATE_LIMIT_REQUESTS = 60
RATE_LIMIT_WINDOW_SECONDS = 60

# User agents that name themselves as crawlers or command-line clients. Bots
# driving a real browser don't show up here, which is why the interaction
# signal exists.
_BOT_UA_RE = re.compile(
    r"bot|crawl|spider|slurp|curl|wget|python|httpclient|scrapy|headless|"
    r"phantom|selenium|puppeteer|playwright|lighthouse|pingdom|uptimerobot|"
    r"facebookexternalhit|monitor|preview",
    re.IGNORECASE,
)


class PageViewIn(BaseModel):
    # The page's resolved path, e.g., "/pete/proj/datasets", with any secret
    # parameter, e.g., an invitation token, left as its placeholder
    path: str = Field(max_length=MAX_PATH_LENGTH)
    # The owner and project a project page belongs to; names, not secrets,
    # which is what lets interest in a project be measured
    owner_name: str | None = Field(default=None, max_length=MAX_NAME_LENGTH)
    project_name: str | None = Field(default=None, max_length=MAX_NAME_LENGTH)
    # Milliseconds between the view and the batch being sent
    dwell_ms: int = Field(default=0, ge=0)


class SignalsIn(BaseModel):
    # Whether the browser was driven (navigator.webdriver)
    webdriver: bool = False
    # Whether any real input, e.g., a pointer, key, or scroll, happened; a
    # bot that only loads pages reports none
    interacted: bool = False


class PageViewsIn(BaseModel):
    views: list[PageViewIn] = Field(max_length=MAX_VIEWS_PER_REQUEST)
    signals: SignalsIn = Field(default_factory=SignalsIn)


def _client_ip(request: Request) -> str:
    # Behind the proxy the socket address is the proxy's, so the forwarded
    # headers are what actually name the visitor. Only ones the proxy sets
    # from the connection, replacing what the client sent: any other, e.g.,
    # a CDN's, is the client's to make up unless a CDN is in front.
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


def _visitor_id(request: Request) -> str:
    """A per-day identifier derived from the request alone.

    The date is mixed in so the same visitor gets a new identifier each day,
    which is what keeps their views from being linkable over time, and the
    secret keeps the value from being reversed without it.
    """
    material = "|".join(
        [
            utcnow().date().isoformat(),
            _client_ip(request),
            request.headers.get("user-agent", ""),
        ]
    )
    digest = hmac.new(
        settings.SECRET_KEY.encode(), material.encode(), hashlib.sha256
    ).hexdigest()
    return digest[:32]


def _is_bot(signals: SignalsIn, user_agent: str) -> bool:
    return signals.webdriver or bool(_BOT_UA_RE.search(user_agent))


def _rate_limited(ip: str, bucket: str = "pageviews") -> bool:
    """Whether this address has used up its allowance, which each kind of
    request, i.e., ``bucket``, has its own.

    Counted in the shared cache so the limit holds across API workers. If the
    cache is unavailable the request goes through: analytics is not worth
    failing a page over, and the caps on body size and views still bound the
    work.
    """
    client = cache.get_client()
    if client is None:
        return False
    key = f"{bucket}:{ip}"
    try:
        count = client.incr(key)
        if count == 1:
            client.expire(key, RATE_LIMIT_WINDOW_SECONDS)
        return count > RATE_LIMIT_REQUESTS
    except Exception:
        return False


def record_download(
    request: Request,
    background_tasks: BackgroundTasks,
    user: User | None,
    project: Project,
    path: str,
    commit_sha: str | None,
    storage: str | None,
) -> None:
    """Count a file downloaded through a project's download link, after the
    response is sent.

    It's under the account of someone who allows usage information, and
    otherwise anonymous, as a page view is. Past the rate limit a download
    still goes through, uncounted.
    """
    if not settings.MIXPANEL_TOKEN:
        return
    if _rate_limited(_client_ip(request), bucket="downloads"):
        return
    consented = user is not None and user.analytics_consent is True
    # Read here, since the task runs once the database session is closed
    background_tasks.add_task(
        mixpanel.track_download,
        distinct_id=str(user.id)
        if user is not None and consented
        else _visitor_id(request),
        anonymous=not consented,
        owner_name=project.owner_account_name,
        project_name=project.name,
        # A private project's file names stay out of analytics
        path=path if project.is_public else None,
        commit_sha=commit_sha,
        storage=storage,
        bot=bool(_BOT_UA_RE.search(request.headers.get("user-agent", ""))),
    )


def _record(
    visitor_id: str,
    views: list[PageViewIn],
    bot: bool,
    interacted: bool,
) -> None:
    for view in views:
        mixpanel.track_anonymous_pageview(
            visitor_id=visitor_id,
            path=view.path,
            bot=bot,
            interacted=interacted,
            dwell_ms=view.dwell_ms,
            owner_name=view.owner_name,
            project_name=view.project_name,
        )


@router.post("/pageviews", status_code=204, include_in_schema=False)
async def post_pageviews(
    request: Request, background_tasks: BackgroundTasks
) -> Response:
    """Record a batch of anonymous page views.

    Deliberately unauthenticated: the visitor is not signed in for this
    purpose, and the request carries no identifier of its own. The browser
    sends this as a `text/plain` beacon, so the body is parsed by hand rather
    than through a JSON content type, which a cross-origin beacon could not
    set without a preflight. Sending to Mixpanel happens after the response,
    since a beacon has nobody waiting on it.
    """
    if not settings.MIXPANEL_TOKEN:
        return Response(status_code=204)
    ip = _client_ip(request)
    if _rate_limited(ip):
        raise HTTPException(429, "Too many requests")
    content_length = request.headers.get("content-length")
    if (
        content_length
        and content_length.isdigit()
        and int(content_length) > MAX_BODY_BYTES
    ):
        raise HTTPException(413, "Batch too large")
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(413, "Batch too large")
    try:
        payload = PageViewsIn.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "Invalid page view batch")
    user_agent = request.headers.get("user-agent", "")
    background_tasks.add_task(
        _record,
        _visitor_id(request),
        payload.views,
        _is_bot(payload.signals, user_agent),
        payload.signals.interacted,
    )
    return Response(status_code=204)


# How long a batch of usage is remembered, so one sent again isn't counted
# twice; longer than a sender keeps one it couldn't send
USAGE_BATCH_TTL_SECONDS = 45 * 24 * 60 * 60
# How long a batch is held while it's being recorded, so one that never
# finished, e.g., in a restart, can be sent again
USAGE_BATCH_CLAIM_SECONDS = 5 * 60
# What Mixpanel takes in one request, so a post is recorded whole or not at
# all
MAX_USAGE_ROWS = 50
MAX_USAGE_BODY_BYTES = 256 * 1024
# How many installs one address can send for in a day, e.g., a campus
# behind one address, which bounds how far made-up ones can inflate the count
MAX_USAGE_INSTALLS_PER_IP = 200

# A command or stage kind, which Calkit names, so it can't hold much else
UsageName = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$", max_length=60),
]


class UsageRow(BaseModel):
    """How often an install used a command in a day, among the uses that
    started and ended the same way.
    """

    day: date
    # What was used, e.g., a CLI command or something done in an extension
    command: UsageName
    outcome: Literal["ok", "error", "interrupted"]
    # What ran it, for the CLI. Not a literal, so a newer one can add one.
    source: UsageName | None = None
    count: int = Field(ge=1, le=100_000)
    # Altogether
    seconds: float = Field(ge=0, le=1e9, allow_inf_nan=False)
    # In the pipeline, for 'calkit run'
    stage_kinds: list[UsageName] = Field(default=[], max_length=200)


class UsagePost(BaseModel):
    # Made up by the client, so it says installs apart but not whose they are
    install_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    # Which of Calkit's clients. Only the CLI sends so far; the hub is
    # deployed ahead of them, so one can be added before it's sent.
    client: Literal["cli", "vscode-ext", "browser-ext"] = "cli"
    # E.g., 0.50.1.dev3+g1a2b3c4
    version: str = Field(
        pattern=r"^[0-9A-Za-z][0-9A-Za-z.+!-]*$", max_length=50
    )
    # An OS name, e.g., darwin
    platform: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]*$", max_length=40)
    # The same whenever the same rows are sent again, so they count once
    batch_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    rows: list[UsageRow] = Field(min_length=1, max_length=MAX_USAGE_ROWS)


@router.post("/usage", status_code=204, include_in_schema=False)
async def post_usage(request: Request) -> Response:
    """Record what an install of one of Calkit's clients was used for.

    Only sent by people who turned it on there. Unauthenticated, so it isn't
    linked to an account. Recorded before answering, unlike page views, so
    a sender that gets anything but a 204 keeps its batch and sends it
    again, and the body is parsed by hand to cap its size first.
    """

    def too_many_installs(ip: str, install_id: str) -> bool:
        # If the cache is unavailable it goes through, as in _rate_limited
        if cache_client is None:
            return False
        key = cache.make_key("usage-installs", utcnow().date().isoformat(), ip)
        try:
            if cache_client.sadd(key, install_id):
                cache_client.expire(key, 2 * 24 * 60 * 60)
            return bool(cache_client.scard(key) > MAX_USAGE_INSTALLS_PER_IP)
        except Exception:
            return False

    if not settings.MIXPANEL_TOKEN:
        return Response(status_code=204)
    ip = _client_ip(request)
    if _rate_limited(ip, bucket="usage"):
        raise HTTPException(429, "Too many requests")
    content_length = request.headers.get("content-length")
    if (
        content_length
        and content_length.isdigit()
        and int(content_length) > MAX_USAGE_BODY_BYTES
    ):
        raise HTTPException(413, "Batch too large")
    body = await request.body()
    if len(body) > MAX_USAGE_BODY_BYTES:
        raise HTTPException(413, "Batch too large")
    try:
        req = UsagePost.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "Invalid usage batch")
    cache_client = cache.get_client()
    if too_many_installs(ip, req.install_id):
        raise HTTPException(429, "Too many requests")
    # A batch already taken, e.g., one sent again by a sender that never
    # heard back, isn't recorded again. It's held only briefly until it's
    # recorded, so a failure here doesn't make the next try look like a
    # repeat. If the cache is unavailable it goes through.
    batch_key = None
    if cache_client is not None and req.batch_id is not None:
        batch_key = cache.make_key("usage-batch", req.install_id, req.batch_id)
        try:
            if not cache_client.set(
                batch_key, 1, nx=True, ex=USAGE_BATCH_CLAIM_SECONDS
            ):
                return Response(status_code=204)
        except Exception:
            batch_key = None
    try:
        await run_in_threadpool(
            mixpanel.track_usage,
            install_id=req.install_id,
            client=req.client,
            version=req.version,
            platform=req.platform,
            rows=[
                row.model_dump(mode="json", exclude_none=True)
                for row in req.rows
            ],
        )
    except Exception as e:
        logger.warning(f"Could not record usage: {e}")
        if cache_client is not None and batch_key is not None:
            try:
                cache_client.delete(batch_key)
            except Exception:
                pass
        raise HTTPException(502, "Could not record usage")
    if cache_client is not None and batch_key is not None:
        try:
            cache_client.set(batch_key, 1, ex=USAGE_BATCH_TTL_SECONDS)
        except Exception:
            pass
    return Response(status_code=204)

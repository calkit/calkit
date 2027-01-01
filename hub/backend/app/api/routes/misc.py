"""Miscellaneous routes."""

import hashlib
import hmac
import json
import logging
import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

import requests
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from pydantic.networks import EmailStr
from sqlalchemy import exists, func
from sqlalchemy.exc import DataError
from sqlalchemy.orm import aliased
from sqlmodel import Session, and_, col, or_, select
from starlette.requests import Request

import app.projects
import app.tasks
from app import arxiv, cache, mixpanel, version
from app.api.deps import (
    CurrentUser,
    CurrentUserOptional,
    SessionDep,
    get_current_active_superuser,
)
from app.config import settings
from app.core import utcnow
from app.db import engine
from app.git import expire_shared_read_clone
from app.messaging import generate_test_email, send_email
from app.models import (
    PLAN_IDS,
    Account,
    Dataset,
    DiscountCode,
    DiscountCodePost,
    Machine,
    Message,
    Notification,
    Org,
    Project,
    RefreshToken,
    User,
    UserExternalCredential,
    UserOrgMembership,
    UserProjectAccess,
    UserToken,
)
from app.stripe import stripe
from app.subscriptions import SubscriptionPlan, get_plans

logger = logging.getLogger(__name__)
router = APIRouter()


class HubVersion(BaseModel):
    version: str


@router.get("/version")
def get_hub_version() -> HubVersion:
    """Return the version of the hub serving this request.

    Deliberately unauthenticated: the frontend shows it before anyone signs
    in, and a client deciding whether it's talking to a hub new enough for
    a given feature shouldn't have to authenticate to find out.
    """
    return HubVersion(version=version.get_version())


@router.post(
    "/test-email/",
    dependencies=[Depends(get_current_active_superuser)],
    status_code=201,
)
def test_email(email_to: EmailStr) -> Message:
    """Test emails."""
    email_data = generate_test_email(email_to=email_to)
    send_email(
        email_to=email_to,
        subject=email_data.subject,
        html_content=email_data.html_content,
    )
    return Message(message="Test email sent")


class TemplatePublic(BaseModel):
    """A template the hub can start a file or project from.

    ``name`` is what ``calkit new`` and the publication routes take, e.g.,
    ``latex/article``; the rest is for showing it in a list.
    """

    name: str
    kind: str
    title: str
    description: str | None = None
    # The kinds of document it starts, e.g., slides, as publications' and
    # presentations' kinds are named, or None for a project template
    document_kinds: list[str] | None = None
    # A project template's folder in its repo, if kept among others, which
    # then comes without its history
    subdir: str | None = None


@router.get("/templates")
def get_templates(kind: str | None = None) -> list[TemplatePublic]:
    """List the templates in the calkit registry, optionally of one kind.

    Read from the package rather than repeated in the frontend, so adding
    one there is enough. In registry order, which is the order they should
    be offered in.
    """
    import calkit.templates

    try:
        templates = calkit.templates.get_templates(kind=kind)
    except ValueError:
        raise HTTPException(404, f"Unknown template kind '{kind}'")
    return [
        TemplatePublic(
            # How the template is asked for, which differs by kind: a LaTeX
            # template is named within this package, a project template is
            # a project on a hub.
            name=template.ref,
            kind=template.kind,
            title=template.title or template.name,
            description=template.description,
            document_kinds=None
            if template.kind == "project"
            else template.get_document_kinds(),
            subdir=getattr(template, "subdir", None),
        )
        for template in templates
    ]


class DiscountCodePublic(BaseModel):
    id: uuid.UUID
    is_valid: bool = True
    reason: str | None = None
    n_users: int | None = None
    price: float | None = None
    months: int | None = None
    plan_name: str | None = None


@router.get("/discount-codes/{discount_code}")
def get_discount_code(
    discount_code: str,
    session: SessionDep,
    current_user: CurrentUser,
    n_users: int = 1,
) -> DiscountCodePublic:
    try:
        code = session.get(DiscountCode, discount_code)
    except DataError:
        raise HTTPException(422, "Code is invalid")
    if code is None:
        raise HTTPException(404, "Code does not exist")
    # Check if this code has been redeemed
    if code.redeemed is not None:
        return DiscountCodePublic(
            id=code.id, is_valid=False, reason="Code has been redeemed"
        )
    # Check if this code is no longer valid
    now = utcnow()
    if code.valid_from is not None and now < code.valid_from:
        return DiscountCodePublic(
            id=code.id, is_valid=False, reason="Code is not yet active"
        )
    if code.valid_until is not None and now > code.valid_until:
        return DiscountCodePublic(
            id=code.id, is_valid=False, reason="Code is not yet active"
        )
    # Check if this code was created for a particular user
    if code.created_for_account_id is not None:
        if current_user.account.id != code.created_for_account_id:
            return DiscountCodePublic(
                id=code.id,
                is_valid=False,
                reason="Code was not created for this account",
            )
    if code.n_users != n_users:
        return DiscountCodePublic(
            id=code.id,
            is_valid=False,
            reason=f"Number of users does not match ({code.n_users})",
        )
    return DiscountCodePublic.model_validate(
        code.model_dump() | {"plan_name": code.plan_name}
    )


@router.post("/discount-codes")
def post_discount_code(
    session: SessionDep,
    req: DiscountCodePost,
    current_user: User = Depends(get_current_active_superuser),
) -> DiscountCode:
    created_for_account_id = None
    if req.created_for_account_name is not None:
        account = session.exec(
            select(Account).where(
                Account.name == req.created_for_account_name.lower()
            )
        ).first()
        if account is None:
            raise HTTPException(400, "Account does not exist")
        created_for_account_id = account.id
    code = DiscountCode.model_validate(
        req,
        update=dict(
            created_by_user_id=current_user.id,
            created_for_account_id=created_for_account_id,
            plan_id=PLAN_IDS[req.plan_name],
        ),
    )
    session.add(code)
    session.commit()
    session.refresh(code)
    return code


class UserStats(BaseModel):
    total: int
    verified: int
    likely_human: int = Field(
        description=(
            "Users with a GitHub or other connected identity, a verified "
            "email, an invitation to a project or org, a personal access "
            "token, or sessions on two or more days. Password signup checks "
            "none of these, so it's how bot accounts get in."
        )
    )


class ProjectStats(BaseModel):
    total: int
    public: int
    private: int
    # Distinct accounts, user or org, owning at least one
    owners: int
    # Committed to at least a day after creation, i.e., used rather than
    # started and left
    worked_on: int
    updated_last_90_days: int


class ActiveCounts(BaseModel):
    last_day: int
    last_7_days: int
    last_30_days: int


class AnalyticsStats(BaseModel):
    active_users: ActiveCounts = Field(
        description=(
            "Likely human users with any event in Mixpanel, sent by the "
            "hub's backend or frontend, so last_30_days is MAU. Only users "
            "who accepted analytics are tracked, so this is a lower bound."
        )
    )
    active_visitors: ActiveCounts = Field(
        description=(
            "Active users plus visitors who accepted analytics and, without "
            "signing in, sent two or more events on a day, at least one "
            "after input. Anonymous page views aren't counted, since their "
            "IDs change daily."
        )
    )
    human_visits: ActiveCounts = Field(
        description=(
            "Visitor-days from visitors who didn't accept analytics, i.e., "
            "distinct (UTC day, visitor) pairs with a page view in the "
            "window that followed input and wasn't from a bot. Not unique "
            "people: their IDs reset daily, so one person visiting on three "
            "days counts three times."
        )
    )
    human_project_visits: ActiveCounts = Field(
        description=(
            "Human visits as above that included a project page, leaving out "
            "projects owned by excluded accounts"
        )
    )
    active_cli_users: ActiveCounts = Field(
        description=(
            "People who ran a CLI command in the window and share usage, so "
            "last_30_days is the CLI's MAU. Sharing is off unless turned "
            "on, so this is a lower bound. Told apart by a random ID for "
            "each install, not an account, so someone using two machines "
            "counts twice and none are excluded."
        )
    )
    projects_viewed: ActiveCounts = Field(
        description=(
            "Distinct projects, not owned by excluded accounts, with human "
            "visits as above"
        )
    )


class MachineStats(BaseModel):
    # Linked and not revoked, and the distinct users they belong to
    linked: int
    users: int
    users_online: ActiveCounts = Field(
        description="Users with a linked machine that checked in"
    )
    users_connected: ActiveCounts = Field(
        description=(
            "Users who connected to one of their machines from the browser, "
            "so last_30_days is the feature's MAU"
        )
    )


class HubStats(BaseModel):
    users: UserStats
    projects: ProjectStats
    machines: MachineStats | None = None
    excluded_accounts: list[str]
    analytics: AnalyticsStats | None = Field(
        default=None,
        description="From Mixpanel; null when not configured or unreachable",
    )


@router.get("/stats", dependencies=[Depends(get_current_active_superuser)])
def get_hub_stats(
    session: SessionDep,
    exclude: Annotated[list[str], Query()] = [],
    include_superusers: bool = False,
) -> HubStats:
    """Count the hub's users and projects, e.g., to report usage.

    Superusers and what their accounts own are left out by default, since
    staff and their demos aren't usage. ``exclude`` names more accounts to
    leave out, e.g., an org holding examples. Subprojects count with their
    parent rather than on their own. Activity follows ``Project.updated``,
    which tracks the latest commit the hub has seen. ``analytics`` comes from
    Mixpanel, when read access to it is configured.
    """

    def count_projects(*conditions: Any) -> int:
        query = select(func.count()).select_from(Project)
        return session.exec(query.where(*project_filter, *conditions)).one()

    def count_active(last_seen: dict[str, float]) -> ActiveCounts:
        now = time.time()
        n = [
            sum(t >= now - days * 86400 for t in last_seen.values())
            for days in (1, 7, 30)
        ]
        return ActiveCounts(last_day=n[0], last_7_days=n[1], last_30_days=n[2])

    # Accounts to leave out, by name and, unless asked not to, superusers'
    excluded_conditions = [col(Account.name).in_({n.lower() for n in exclude})]
    if not include_superusers:
        superuser_ids = select(User.id).where(col(User.is_superuser))
        excluded_conditions.append(col(Account.user_id).in_(superuser_ids))
    excluded = session.exec(select(Account).where(or_(*excluded_conditions)))
    excluded_accounts = sorted(excluded, key=lambda a: a.name)
    excluded_account_ids = [a.id for a in excluded_accounts]
    excluded_user_ids = [a.user_id for a in excluded_accounts if a.user_id]
    # Users, and which of them look like people rather than bots, by
    # anything a signup form alone can't produce
    user_filter = col(User.id).not_in(excluded_user_ids)
    likely_human = or_(
        col(User.email_verified_at).is_not(None),
        exists().where(
            col(Account.user_id) == User.id,
            col(Account.github_name).is_not(None),
        ),
        exists().where(col(UserExternalCredential.user_id) == User.id),
        # Invited, as opposed to access cached from GitHub
        exists().where(
            col(UserProjectAccess.user_id) == User.id,
            col(UserProjectAccess.role_id).is_not(None),
        ),
        exists().where(col(UserOrgMembership.user_id) == User.id),
        exists().where(col(UserToken.user_id) == User.id),
        # Refresh tokens are minted at login and each refresh, never deleted
        select(func.count(func.distinct(func.date(RefreshToken.created))))
        .where(col(RefreshToken.user_id) == User.id)
        .scalar_subquery()
        >= 2,
    )
    n_users = session.exec(
        select(func.count()).select_from(User).where(user_filter)
    ).one()
    n_verified = session.exec(
        select(func.count())
        .select_from(User)
        .where(user_filter, col(User.email_verified_at).is_not(None))
    ).one()
    n_likely_human = session.exec(
        select(func.count()).select_from(User).where(user_filter, likely_human)
    ).one()
    # Projects
    project_filter = [
        col(Project.derived_from_project_id).is_(None),
        app.projects.top_level_clause(),
        col(Project.owner_account_id).not_in(excluded_account_ids),
    ]
    n_public = count_projects(col(Project.is_public))
    n_private = count_projects(col(Project.is_public).is_(False))
    n_owners = session.exec(
        select(func.count(func.distinct(Project.owner_account_id))).where(
            *project_filter
        )
    ).one()
    # Machines, by when each user's last checked in and was connected to
    machine_filter = [
        col(Machine.is_active),
        col(Machine.user_id).not_in(excluded_user_ids),
    ]
    online: dict[str, float] = {}
    connected: dict[str, float] = {}
    n_machines = 0
    for user_id, last_seen, last_used in session.exec(
        select(Machine.user_id, Machine.last_seen, Machine.last_used).where(
            *machine_filter
        )
    ):
        n_machines += 1
        key = str(user_id)
        online.setdefault(key, 0.0)
        for times, when in [(online, last_seen), (connected, last_used)]:
            if when is not None:
                ts = when.replace(tzinfo=UTC).timestamp()
                times[key] = max(ts, times.get(key, 0.0))
    machines = MachineStats(
        linked=n_machines,
        users=len(online),
        users_online=count_active(online),
        users_connected=count_active(connected),
    )
    # Analytics, counting users only if they're likely human and visitors
    # only on days they looked like a person
    analytics = None
    usage = mixpanel.get_usage()
    if usage is not None:
        people = usage.people
        excluded_ids = {str(i) for i in excluded_user_ids}
        candidate_ids: set[uuid.UUID] = set()
        for distinct_id, (_, _, is_account) in people.items():
            if not is_account:
                continue
            try:
                candidate_ids.add(uuid.UUID(distinct_id))
            except ValueError:
                pass
        user_ids = {
            str(user_id): is_human
            for user_id, is_human in session.exec(
                select(User.id, likely_human).where(
                    col(User.id).in_(candidate_ids)
                )
            )
        }
        # Accounts no longer here, e.g., deleted, count as neither
        active_users = {
            k: t
            for k, (t, _, is_account) in people.items()
            if is_account and user_ids.get(k) and k not in excluded_ids
        }
        active_visitors = active_users | {
            k: engaged
            for k, (_, engaged, is_account) in people.items()
            if not is_account and engaged
        }
        # Anonymous visits, by visitor-day and by project
        excluded_names = {a.name.lower() for a in excluded_accounts}
        visits: dict[str, float] = {}
        project_visits: dict[str, float] = {}
        projects_viewed: dict[str, float] = {}
        for day, visitor, owner, project, t in usage.visits:
            visit = f"{day} {visitor}"
            visits[visit] = max(t, visits.get(visit, 0.0))
            if owner and project and owner.lower() not in excluded_names:
                project_visits[visit] = max(t, project_visits.get(visit, 0.0))
                viewed = f"{owner.lower()}/{project.lower()}"
                projects_viewed[viewed] = max(
                    t, projects_viewed.get(viewed, 0.0)
                )
        analytics = AnalyticsStats(
            active_users=count_active(active_users),
            active_visitors=count_active(active_visitors),
            human_visits=count_active(visits),
            human_project_visits=count_active(project_visits),
            projects_viewed=count_active(projects_viewed),
            active_cli_users=count_active(usage.cli_users),
        )
    return HubStats(
        users=UserStats(
            total=n_users, verified=n_verified, likely_human=n_likely_human
        ),
        projects=ProjectStats(
            total=n_public + n_private,
            public=n_public,
            private=n_private,
            owners=n_owners,
            worked_on=count_projects(
                col(Project.updated)
                >= col(Project.created) + timedelta(days=1)
            ),
            updated_last_90_days=count_projects(
                col(Project.updated) >= utcnow() - timedelta(days=90)
            ),
        ),
        machines=machines,
        excluded_accounts=[a.name for a in excluded_accounts],
        analytics=analytics,
    )


@router.get(
    "/background-jobs", dependencies=[Depends(get_current_active_superuser)]
)
def get_background_jobs(
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> app.tasks.BackgroundJobs:
    """List what the hub's worker is running, will run, and ran lately."""
    return app.tasks.get_jobs(limit=limit)


class BackgroundJobPost(BaseModel):
    # As "owner/name"
    project: str


@router.post(
    "/background-jobs", dependencies=[Depends(get_current_active_superuser)]
)
def post_background_job(
    req: BackgroundJobPost, session: SessionDep
) -> Message:
    """Read a project's repo again, as if it was just pushed to."""
    owner_name, _, project_name = req.project.partition("/")
    project = app.projects.find_project(session, owner_name, project_name)
    if project is None:
        raise HTTPException(404, "Project not found")
    expire_shared_read_clone(project, None)
    if not app.tasks.enqueue_warm(
        project.owner_account_name, project.address, force=True
    ):
        raise HTTPException(503, "Can't queue job")
    return Message(message="Queued")


@router.post("/events/github", include_in_schema=False)
async def post_github_event(request: Request) -> Message:
    """Receive the GitHub App's webhook deliveries.

    A push means everything the project view derives from the repo is now out
    of date, and that nobody is waiting on it yet -- so it's the moment to
    recompute. The work is queued rather than done here; see ``app.warm``.

    One webhook is configured on the App, not per repository, so every repo
    the App is installed on delivers here. Namespaced under ``/events``
    alongside anywhere else news about a project might come from.
    """
    body = await request.body()
    secret = settings.GH_WEBHOOK_SECRET
    if not secret:
        # Refusing is the safe default: without a secret there is no way to
        # tell a real delivery from anyone who found the URL.
        logger.warning("Refused a GitHub webhook: no GH_WEBHOOK_SECRET set")
        raise HTTPException(503, "Webhooks are not configured")
    expected = (
        "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    )
    signature = request.headers.get("x-hub-signature-256", "")
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(401, "Bad signature")
    if request.headers.get("x-github-event") != "push":
        return Message(message="Ignored")
    cache.set_json(
        app.tasks.LAST_GITHUB_PUSH_KEY,
        datetime.now(UTC).isoformat(),
        ttl=30 * 86400,
    )
    try:
        payload = json.loads(body)
    except ValueError:
        # Signed, so this came from GitHub, but it isn't what we expect.
        # A bad request is the honest answer; a 500 would say it was ours.
        raise HTTPException(400, "Body is not JSON")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Body is not an object")
    repo = (payload.get("repository") or {}).get("full_name")
    if not repo or "/" not in repo:
        return Message(message="Ignored")
    # The App is installed on a GitHub repo, which is not always named the
    # same as the Calkit project, so match on the repo we cloned from.
    # `github_repo` is derived rather than stored, so the query goes against
    # the URL column it is derived from, with and without the .git suffix
    # that clone URLs sometimes carry.
    base = f"https://github.com/{repo}"
    with Session(engine) as session:
        projects = session.exec(
            select(Project).where(
                func.lower(Project.git_repo_url).in_(
                    [base.lower(), f"{base.lower()}.git"]
                )
            )
        ).all()
        # Read the names while the session is still open: the owner's name
        # comes off a relationship, and the objects are detached after this.
        slugs = [(p.owner_account_name, p.address) for p in projects]
        # Warming is queued; this makes the push visible to the next read
        # without waiting for it. "refs/heads/main" -> "main".
        branch = str(payload.get("ref") or "").removeprefix("refs/heads/")
        for project in projects:
            expire_shared_read_clone(project, branch or None)
    if not slugs:
        logger.info(f"No project tracks {repo}")
        return Message(message="Ignored")
    queued = sum(
        1 for owner, name in slugs if app.tasks.enqueue_warm(owner, name)
    )
    return Message(message=f"Queued {queued}")


@router.post("/stripe-events", include_in_schema=False)
async def post_stripe_event(request: Request):
    # This comes directly from the Stripe example server app
    # You can use webhooks to receive information about asynchronous payment
    # events
    # For more about our webhook events check out
    # https://stripe.com/docs/webhooks
    webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET")
    request_data = await request.json()
    if webhook_secret:
        # Retrieve the event by verifying the signature using the raw body and
        # secret if webhook signing is configured
        signature = request.headers.get("stripe-signature")
        try:
            event = stripe.Webhook.construct_event(
                payload=request.data,
                sig_header=signature,
                secret=webhook_secret,
            )
            data = event["data"]
        except Exception as e:
            return e
        event_type = event["type"]
    else:
        data = request_data["data"]
        event_type = request_data["type"]
    data_object = data["object"]
    if event_type == "invoice.payment_succeeded":
        if data_object["billing_reason"] == "subscription_create":
            # The subscription automatically activates after successful payment
            # Set the payment method used to pay the first invoice
            # as the default payment method for that subscription
            subscription_id = data_object["subscription"]
            payment_intent_id = data_object["payment_intent"]
            # Retrieve the payment intent used to pay the subscription
            payment_intent = stripe.PaymentIntent.retrieve(payment_intent_id)
            # Set the default payment method
            stripe.Subscription.modify(
                subscription_id,
                default_payment_method=payment_intent.payment_method,
            )
            print(
                "Default payment method set for subscription:"
                + payment_intent.payment_method
            )
    elif event_type == "invoice.payment_failed":
        # If the payment fails or the customer does not have a valid payment
        # method,
        # an invoice.payment_failed event is sent, the subscription becomes
        # past_due
        # Use this webhook to notify your user that their payment has
        # failed and to retrieve new card details.
        # print(data)
        print("Invoice payment failed: %s", event.id)
    elif event_type == "invoice.finalized":
        # If you want to manually send out invoices to your customers
        # or store them locally to reference to avoid hitting Stripe rate
        # limits
        # print(data)
        print("Invoice finalized: %s", event.id)
    elif event_type == "customer.subscription.deleted":
        # handle subscription cancelled automatically based
        # upon your subscription settings. Or if the user cancels it.
        # print(data)
        print("Subscription canceled: %s", event.id)


class PresignedUrlRequest(BaseModel):
    path: str
    method: Literal["get", "put"] = "get"


@router.post("/presigned-urls", include_in_schema=False)
def post_presigned_url(
    current_user: CurrentUser, session: SessionDep, req: PresignedUrlRequest
):
    from app.storage import get_object_url

    if not current_user.is_superuser:
        raise HTTPException(403)
    return get_object_url(req.path, method=req.method)


@router.get("/subscription-plans")
def get_subscription_plans(
    current_user: CurrentUser,
) -> list[SubscriptionPlan]:
    return get_plans()


class SearchResultItem(BaseModel):
    kind: Literal["project", "org", "dataset"]
    name: str
    title: str | None = None
    description: str | None = None
    owner_name: str | None = None
    project_name: str | None = None


class SearchResults(BaseModel):
    results: list[SearchResultItem]


@router.get("/search")
def global_search(
    q: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    limit: int = 5,
) -> SearchResults:
    """Search projects, orgs, and datasets visible to the current user.

    Parameters
    ----------
    q:
        Query string matched case-insensitively against names, titles,
        and descriptions. Short queries (<2 chars) return no results.
    limit:
        Maximum number of results returned per category.
    """
    if not q or len(q) < 2:
        return SearchResults(results=[])
    pattern = f"%{q}%"
    results: list[SearchResultItem] = []
    # Projects

    def get_readable_clause(model: Any) -> Any:
        if current_user is None:
            return model.is_public
        return or_(
            model.is_public,
            model.owner_account_id == current_user.account.id,
            # Native Calkit grant (invite) or GitHub-derived access; a row with
            # both null is a cached "no access" result.
            model.user_access_records.any(
                and_(
                    UserProjectAccess.user_id == current_user.id,
                    or_(
                        UserProjectAccess.role_id.is_not(None),
                        UserProjectAccess.github_access.is_not(None),
                    ),
                )
            ),
            model.owner_account.has(
                and_(
                    Account.org_id.is_not(None),  # type: ignore
                    select(UserOrgMembership)
                    .where(
                        UserOrgMembership.user_id == current_user.id,
                        UserOrgMembership.org_id == Account.org_id,
                    )
                    .exists(),
                )
            ),
        )

    # A subproject can be read by whoever can read the top-level project
    # it's nested in, at any depth, except a private submodule, which GitHub
    # decides for each user, so it isn't searched
    readable = (
        select(col(Project.id).label("id"))
        .where(col(Project.superproject_id).is_(None))
        .where(get_readable_clause(Project))
        .cte("readable", recursive=True)
    )
    child = aliased(Project)
    readable = readable.union_all(
        select(child.id)
        .where(child.superproject_id == readable.c.id)
        .where(or_(col(child.path).is_not(None), col(child.is_public)))
    )
    proj_where = col(Project.id).in_(select(readable.c.id))
    proj_where = and_(
        proj_where,
        or_(
            Project.name.ilike(pattern),  # type: ignore
            Project.subproject_name.ilike(pattern),  # type: ignore
            Project.title.ilike(pattern),  # type: ignore
            Project.description.ilike(pattern),  # type: ignore
        ),
    )
    projects = session.exec(
        select(Project)
        .distinct()
        .where(proj_where)
        .order_by(Project.name)  # type: ignore
        .limit(limit)
    ).all()
    for p in projects:
        results.append(
            SearchResultItem(
                kind="project",
                name=p.address,
                title=p.title,
                description=p.description,
                owner_name=p.owner_account_name,
            )
        )
    # Orgs
    org_results = session.exec(
        select(Org)
        .join(Account, Account.org_id == Org.id)  # type: ignore
        .where(Account.name.ilike(pattern))  # type: ignore
        .limit(limit)
    ).all()
    for o in org_results:
        results.append(
            SearchResultItem(
                kind="org",
                name=o.account.name,
                title=o.display_name,
            )
        )
    # Datasets
    if current_user is None:
        ds_where = Project.is_public
    else:
        ds_where = or_(
            Project.is_public,
            Project.owner_account_id == current_user.account.id,
        )
    ds_where = and_(
        ds_where,
        or_(
            Dataset.path.ilike(pattern),  # type: ignore
            Dataset.title.ilike(pattern),  # type: ignore
            Dataset.description.ilike(pattern),  # type: ignore
        ),
    )
    datasets = session.exec(
        select(Dataset)
        .join(Project, Project.id == Dataset.project_id)  # type: ignore
        .where(ds_where)
        .limit(limit)
    ).all()
    for d in datasets:
        results.append(
            SearchResultItem(
                kind="dataset",
                name=d.path,
                title=d.title,
                description=d.description,
                owner_name=d.project.owner_account_name,
                project_name=d.project.address,
            )
        )
    return SearchResults(results=results)


@router.get("/notifications")
def get_notifications(
    current_user: CurrentUser,
    session: SessionDep,
    unread_only: bool = False,
) -> list[Notification]:
    query = select(Notification).where(Notification.user_id == current_user.id)
    if unread_only:
        query = query.where(Notification.read.is_(None))  # type: ignore
    query = query.order_by(Notification.created.desc()).limit(50)  # type: ignore
    return session.exec(query).fetchall()


@router.patch("/notifications/{notification_id}/read")
def mark_notification_read(
    notification_id: uuid.UUID,
    current_user: CurrentUser,
    session: SessionDep,
) -> Notification:
    notification = session.get(Notification, notification_id)
    if notification is None or notification.user_id != current_user.id:
        raise HTTPException(404)
    if notification.read is None:
        notification.read = utcnow()
        session.add(notification)
        session.commit()
        session.refresh(notification)
    return notification


@router.post("/notifications/read-all", status_code=204)
def mark_all_notifications_read(
    current_user: CurrentUser,
    session: SessionDep,
) -> None:
    notifications = session.exec(
        select(Notification).where(
            Notification.user_id == current_user.id,
            Notification.read.is_(None),  # type: ignore
        )
    ).fetchall()
    now = utcnow()
    for n in notifications:
        n.read = now
        session.add(n)
    session.commit()


ARXIV_PDF_TIMEOUT = 30
# arXiv asks that automated readers identify themselves
ARXIV_USER_AGENT = "Calkit/1.0 (+https://calkit.io; support@calkit.io)"


@router.get("/arxiv/{arxiv_id:path}/pdf")
def get_arxiv_pdf(arxiv_id: str, current_user: CurrentUser) -> Response:
    """Stream a paper's PDF from arXiv.

    Proxied rather than pointed at directly because arXiv sends no CORS
    headers, so the PDF viewer can't fetch it from the browser. The ID is
    matched against arXiv's own format, which is what keeps this from
    being a proxy for arbitrary URLs.

    Old-style IDs contain a slash, hence the path converter.
    """
    if not arxiv.is_id(arxiv_id):
        raise HTTPException(422, "Invalid arXiv ID")
    url = arxiv.pdf_url(arxiv_id)
    try:
        resp = requests.get(
            url,
            timeout=ARXIV_PDF_TIMEOUT,
            stream=True,
            headers={"User-Agent": ARXIV_USER_AGENT},
        )
    except requests.RequestException as e:
        logger.warning(f"Failed to fetch arXiv PDF {arxiv_id}: {e}")
        raise HTTPException(502, "Could not reach arXiv")
    # Anything that gives up before streaming has to close the response
    # itself; once streaming starts, the generator below owns it
    try:
        if resp.status_code == 404:
            raise HTTPException(404, "No PDF for this arXiv ID")
        if not resp.ok:
            logger.warning(
                f"arXiv returned {resp.status_code} for PDF {arxiv_id}"
            )
            raise HTTPException(502, "arXiv could not provide this PDF")
        if "pdf" not in resp.headers.get("Content-Type", ""):
            # A withdrawn or unreleased paper answers with an HTML notice
            raise HTTPException(404, "No PDF for this arXiv ID")
    except HTTPException:
        resp.close()
        raise
    headers = {
        # A paper at a given version never changes, so let the browser keep it
        "Cache-Control": "private, max-age=86400",
    }
    if length := resp.headers.get("Content-Length"):
        headers["Content-Length"] = length

    def stream():
        # Closed however the download ends, including a client that
        # disconnects part way through, so the connection goes back to
        # the pool instead of leaking
        try:
            yield from resp.iter_content(chunk_size=64 * 1024)
        finally:
            resp.close()

    return StreamingResponse(
        stream(), media_type="application/pdf", headers=headers
    )

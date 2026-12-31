"""Routes for users."""

import json
import logging
import secrets
import urllib.parse
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, Sequence, get_args

import requests
import sqlalchemy
from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from pydantic import BaseModel, EmailStr, StringConstraints
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import selectinload
from sqlmodel import Field, Session, col, func, or_, select

import app.projects
import app.storage
import app.stripe
import app.tasks
import calkit.google
import calkit.invenio
import calkit.releases
from app import mixpanel, users, zotero
from app.api.deps import (
    PAT_SELECTOR_END_CHAR_IDX,
    PAT_SELECTOR_LENGTH_BYTES,
    PAT_VERIFIER_LENGTH_BYTES,
    CurrentSession,
    CurrentUser,
    NoMachineSessionToken,
    SessionDep,
    SessionUser,
    SignedIn,
    TokenDep,
    get_current_active_superuser,
    get_current_session,
)
from app.api.routes.login import CLI_LOGIN_DESCRIPTION
from app.config import settings
from app.core import utcnow
from app.github import token_resp_text_to_dict
from app.messaging import (
    generate_new_account_email,
    generate_verify_email_email,
    send_email,
)
from app.models import (
    Account,
    DiscountCode,
    GoogleComponent,
    GoogleComponentKind,
    GoogleComponentsPut,
    GoogleComponentsPutResponse,
    GoogleDocument,
    GoogleDocumentComment,
    GoogleDocumentEditsPost,
    GoogleFigurePut,
    GoogleFile,
    GoogleSlides,
    GoogleSlideTagsPost,
    GoogleSlideTagsResponse,
    Message,
    OnboardingFlagPost,
    OnboardingFlags,
    Project,
    ProjectGoogleFile,
    RefreshToken,
    StorageUsage,
    SubscriptionUpdate,
    Token,
    UpdatePassword,
    UpdateSubscriptionResponse,
    User,
    UserAdminPublic,
    UserCreate,
    UserExternalCredential,
    UserOnboardingFlag,
    UserPublic,
    UserRegister,
    UsersPublic,
    UserSubscription,
    UserSubscriptionAdminUpdate,
    UserToken,
    UserTokenPublic,
    UserUpdate,
    UserUpdateMe,
)
from app.security import (
    get_password_hash,
    hash_token_verifier,
    verify_password,
)
from app.storage import get_storage_usage
from app.subscriptions import (
    PLAN_IDS,
    get_account_storage_limit,
    get_monthly_price,
    get_storage_limit,
)
from calkit.overleaf import AuthError, WebClient

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/users", dependencies=[Depends(get_current_active_superuser)])
def read_users(
    session: SessionDep,
    skip: int = 0,
    limit: int = 100,
    search_for: str | None = None,
    sort_by: Literal["created", "email", "full_name"] = "created",
    descending: bool = True,
) -> UsersPublic:
    """Retrieve users, optionally searched and sorted.

    Sorted newest-first by default: the reason to open this page is usually
    to see who just signed up, which is the one thing an unordered page of
    a few hundred users can't tell you.
    """
    where_clause = None
    if search_for:
        # The search is a substring, so LIKE's own wildcards in it are
        # characters to find, not patterns to match.
        escaped = (
            search_for.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        pattern = f"%{escaped}%"
        where_clause = or_(
            col(User.email).ilike(pattern, escape="\\"),
            col(User.full_name).ilike(pattern, escape="\\"),
            # The GitHub username lives on the account, not the user.
            col(Account.github_name).ilike(pattern, escape="\\"),
            col(Account.name).ilike(pattern, escape="\\"),
        )
    # Signup time and GitHub name live on the account, which is created with
    # the user, so both searching and ordering need the join. The count
    # takes the same one so the two can't disagree.
    count_statement = (
        select(func.count())
        .select_from(User)
        .outerjoin(Account, col(Account.user_id) == col(User.id))
    )
    statement = (
        select(User)
        .outerjoin(Account, col(Account.user_id) == col(User.id))
        # Each user's signup time and GitHub name come off the account,
        # which would otherwise be a query per row of the page.
        .options(
            selectinload(User.account),  # type: ignore[arg-type]
            selectinload(User.subscription),  # type: ignore[arg-type]
        )
    )
    if where_clause is not None:
        count_statement = count_statement.where(where_clause)
        statement = statement.where(where_clause)
    count = session.exec(count_statement).one()
    order_column = {
        "created": Account.created,
        "email": User.email,
        "full_name": User.full_name,
    }[sort_by]
    statement = statement.order_by(
        sqlalchemy.desc(order_column)  # type: ignore
        if descending
        else sqlalchemy.asc(order_column)  # type: ignore
    )
    users = session.exec(statement.offset(skip).limit(limit)).all()
    # Project counts for the whole page in one query
    account_ids = [u.account.id for u in users if u.account is not None]
    project_counts = {
        account_id: (n, n_private)
        for account_id, n, n_private in session.exec(
            select(
                Project.owner_account_id,
                func.count(),
                func.count().filter(col(Project.is_public).is_(False)),
            )
            .where(col(Project.owner_account_id).in_(account_ids))
            .group_by(col(Project.owner_account_id))
        ).all()
    }
    data = []
    for user in users:
        n, n_private = (
            project_counts.get(user.account.id, (0, 0))
            if user.account is not None
            else (0, 0)
        )
        data.append(
            UserAdminPublic.model_validate(
                user, update=dict(n_projects=n, n_private_projects=n_private)
            )
        )
    return UsersPublic(data=data, count=count)


@router.post("/users", dependencies=[Depends(get_current_active_superuser)])
def create_user(*, session: SessionDep, user_in: UserCreate) -> UserPublic:
    """Create new user."""
    user = users.get_user_by_email(session=session, email=user_in.email)
    if user:
        raise HTTPException(
            status_code=400,
            detail="The user with this email already exists in the system.",
        )
    user = users.create_user(session=session, user_create=user_in)
    if settings.emails_enabled and user_in.email:
        email_data = generate_new_account_email(
            email_to=user_in.email,
            username=user_in.email,
            password=user_in.password,
        )
        send_email(
            email_to=user_in.email,
            subject=email_data.subject,
            html_content=email_data.html_content,
        )
    return user


@router.patch("/user")
def update_current_user(
    *,
    session: SessionDep,
    user_in: UserUpdateMe,
    current_user: CurrentUser,
    token: TokenDep,
) -> UserPublic:
    """Update own user.

    Changing the email takes a signed-in session, not a token.
    """
    if user_in.email and user_in.email.lower() == current_user.email.lower():
        # Same address, so only the case changes
        current_user.email = user_in.email
    elif user_in.email:
        signed_in = get_current_session(session, token)
        existing_user = users.get_user_by_email(
            session=session, email=user_in.email
        )
        if existing_user and existing_user.id != current_user.id:
            raise HTTPException(
                status_code=409, detail="User with this email already exists"
            )
        users.change_email(
            session=session,
            user=current_user,
            new_email=user_in.email,
            code=user_in.email_code,
            keep_session=signed_in.session_id,
        )
    user_data = user_in.model_dump(
        exclude_unset=True, exclude={"email", "email_code"}
    )
    current_user.sqlmodel_update(user_data)
    session.add(current_user)
    session.commit()
    session.refresh(current_user)
    return current_user


class EmailChangeCode(BaseModel):
    email: EmailStr


@router.post("/user/email-change-code")
def post_user_email_change_code(
    req: EmailChangeCode, signed_in: CurrentSession, session: SessionDep
) -> Message:
    """Email the current address a code for changing it to another, which
    only works for that address.
    """
    if not settings.emails_enabled:
        raise HTTPException(503, "Email isn't configured on this server")
    users.send_email_change_code(
        session=session, user=signed_in.user, new_email=req.email
    )
    return Message(message="Code sent")


@router.post("/user/sessions/end-others")
def post_user_sessions_end_others(
    session: SessionDep, signed_in: CurrentSession
) -> Message:
    """Sign out of every other session, e.g., other browsers and CLIs."""
    users.end_sign_in_sessions(
        session=session, user=signed_in.user, keep=signed_in.session_id
    )
    session.commit()
    return Message(message="Signed out of other sessions")


@router.patch("/user/password")
def update_current_user_password(
    *, session: SessionDep, body: UpdatePassword, signed_in: CurrentSession
) -> Message:
    """Update own password, signing out everywhere else."""
    current_user = signed_in.user
    if not verify_password(
        body.current_password, current_user.hashed_password
    ):
        raise HTTPException(status_code=400, detail="Incorrect password")
    if body.current_password == body.new_password:
        raise HTTPException(
            status_code=400,
            detail="New password cannot be the same as the current one",
        )
    hashed_password = get_password_hash(body.new_password)
    current_user.hashed_password = hashed_password
    session.add(current_user)
    users.end_sign_in_sessions(
        session=session, user=current_user, keep=signed_in.session_id
    )
    session.commit()
    return Message(message="Password updated successfully")


@router.get("/user")
def get_current_user(
    current_user: CurrentUser, request: Request
) -> UserPublic:
    """Get current user."""
    user = UserPublic.model_validate(current_user)
    if not getattr(request.state, "repo_bound_token", False):
        return user
    # Only what a run needs to check that it's signed in
    return UserPublic(
        id=user.id,
        created=user.created,
        email=f"{user.github_username}@users.noreply.github.com",
        github_username=user.github_username,
        email_verified=False,
        can_link_machines=False,
        subscription=None,
    )


@router.post("/user/email-verification")
def post_user_email_verification(
    current_user: CurrentUser, session: SessionDep
) -> Message:
    """Email the current user a code and a link to prove the address is theirs.

    The code is good for a quarter hour and the link for a day; asking
    again replaces both, no more than once a minute.
    """
    if current_user.email_verified:
        raise HTTPException(400, "This email is already verified")
    if not settings.emails_enabled:
        raise HTTPException(503, "Email isn't configured on this server")
    code, token = users.create_email_verification(
        session=session, user=current_user
    )
    email_data = generate_verify_email_email(
        email_to=current_user.email, code=code, token=token
    )
    send_email(
        email_to=current_user.email,
        subject=email_data.subject,
        html_content=email_data.html_content,
    )
    return Message(message="Verification email sent")


class EmailVerificationConfirm(BaseModel):
    code: str = Field(min_length=6, max_length=6)


@router.post("/user/email-verification/confirm")
def post_user_email_verification_confirm(
    req: EmailVerificationConfirm,
    current_user: CurrentUser,
    session: SessionDep,
) -> UserPublic:
    """Enter the emailed code; the user comes back with the email verified."""
    if current_user.email_verified:
        return UserPublic.model_validate(current_user)
    user = users.confirm_email_verification_code(
        session=session, user=current_user, code=req.code
    )
    return UserPublic.model_validate(user)


class EmailVerificationToken(BaseModel):
    token: str


@router.post("/verify-email")
def post_verify_email(
    req: EmailVerificationToken, session: SessionDep
) -> Message:
    """Follow the link in the verification email.

    No login needed, since the link may well be opened in a browser that
    isn't signed in; the token is what proves the address.
    """
    users.confirm_email_verification_token(session=session, token=req.token)
    return Message(message="Email verified")


def cancel_subscriptions(user: User) -> None:
    """Cancel a user's paid subscription before deleting them, so they stop
    being charged, refusing to go on if it can't be.
    """
    if user.subscription is None or user.subscription.processor != "stripe":
        return
    try:
        app.stripe.cancel_user_subscriptions(user)
    except Exception as e:
        logger.error(f"Failed to cancel subscription for {user.email}: {e}")
        raise HTTPException(502, "Failed to cancel subscription; try again")


@router.delete("/user")
def delete_current_user(
    session: SessionDep, current_user: CurrentUser
) -> Message:
    """Delete own user."""
    if current_user.is_superuser:
        raise HTTPException(
            status_code=403,
            detail="Super users are not allowed to delete themselves",
        )
    # TODO: If they user is the owner of any orgs, delete them and cancel
    # their subscriptions, if applicable
    cancel_subscriptions(current_user)
    # Before their Google account is forgotten, since it may be how projects
    # shared files with others; what fails is logged
    app.projects.revoke_google_file_grants(
        session=session, user=current_user, everywhere=True
    )
    if credential := users.get_external_credential(
        session=session, user=current_user, provider="google"
    ):
        users.revoke_google_token(credential)
    session.delete(current_user)
    session.commit()
    return Message(message="User deleted successfully")


@router.post("/users/signup")
def register_user(session: SessionDep, user_in: UserRegister) -> UserPublic:
    """Create a new user with email + password, without a GitHub account.

    Such users can collaborate on projects (e.g. via invite links) but cannot
    own projects until git hosting is decoupled from GitHub.
    """
    user = users.get_user_by_email(session=session, email=user_in.email)
    if user:
        raise HTTPException(
            status_code=400,
            detail="A user with this email already exists in the system",
        )
    user_create = UserCreate.model_validate(user_in)
    user = users.create_user(session=session, user_create=user_create)
    users.apply_analytics_consent(
        session=session, user=user, consent=user_in.analytics_consent
    )
    mixpanel.user_signed_up(user, provider="email")
    return user


@router.get(
    "/users/{user_id}/storage",
    dependencies=[Depends(get_current_active_superuser)],
)
def get_user_storage_by_id(
    user_id: uuid.UUID, session: SessionDep
) -> StorageUsage:
    """Get a user's storage usage, which is slow enough to list a page of
    users without, so it's fetched per user.
    """
    user = session.get(User, user_id)
    if user is None or user.account is None:
        raise HTTPException(404)
    plan_name = (
        user.subscription.plan_name
        if user.subscription is not None
        else "free"
    )
    return StorageUsage(
        limit_gb=get_storage_limit(plan_name),  # type: ignore[arg-type]
        used_gb=get_storage_usage(owner_name=user.account.name),
    )


@router.get("/users/{user_id}")
def read_user_by_id(
    user_id: uuid.UUID, session: SessionDep, current_user: CurrentUser
) -> UserPublic:
    """Get a specific user by ID."""
    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(404)
    if user == current_user:
        return UserPublic.model_validate(user)
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=403,
            detail="The user doesn't have enough privileges",
        )
    return UserPublic.model_validate(user)


@router.patch(
    "/users/{user_id}",
    dependencies=[Depends(get_current_active_superuser)],
    response_model=UserPublic,
)
def update_user(
    *,
    session: SessionDep,
    user_id: uuid.UUID,
    user_in: UserUpdate,
) -> UserPublic:
    """Update a user."""
    db_user = session.get(User, user_id)
    if not db_user:
        raise HTTPException(
            status_code=404,
            detail="A user with this ID does not exist in the system",
        )
    if user_in.email:
        existing_user = users.get_user_by_email(
            session=session, email=user_in.email
        )
        if existing_user and existing_user.id != user_id:
            raise HTTPException(
                status_code=409, detail="User with this email already exists"
            )
    db_user = users.update_user(
        session=session, db_user=db_user, user_in=user_in
    )
    return db_user


@router.put(
    "/users/{user_id}/subscription",
    dependencies=[Depends(get_current_active_superuser)],
)
def put_user_subscription_admin(
    *,
    session: SessionDep,
    user_id: uuid.UUID,
    req: UserSubscriptionAdminUpdate,
) -> UserSubscription:
    """Set a user's subscription directly, without touching Stripe."""
    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    paid_until = req.paid_until
    # Stored naive in UTC, so it compares against utcnow()
    if paid_until is not None and paid_until.tzinfo is not None:
        paid_until = paid_until.astimezone(UTC).replace(tzinfo=None)
    # Update in place so Stripe references survive an admin edit
    subscription = user.subscription
    if subscription is None:
        subscription = UserSubscription(
            user_id=user.id,
            period_months=req.period_months,
            plan_id=PLAN_IDS[req.plan_name],
            price=req.price,
        )
        user.subscription = subscription
    subscription.plan_id = PLAN_IDS[req.plan_name]
    subscription.period_months = req.period_months
    subscription.price = req.price
    subscription.paid_until = paid_until
    session.commit()
    session.refresh(subscription)
    return subscription


@router.delete(
    "/users/{user_id}", dependencies=[Depends(get_current_active_superuser)]
)
def delete_user(
    session: SessionDep, current_user: CurrentUser, user_id: uuid.UUID
) -> Message:
    """Delete a user."""
    user = session.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user == current_user:
        raise HTTPException(
            status_code=403,
            detail="Super users are not allowed to delete themselves",
        )
    cancel_subscriptions(user)
    app.projects.revoke_google_file_grants(
        session=session, user=user, everywhere=True
    )
    if credential := users.get_external_credential(
        session=session, user=user, provider="google"
    ):
        users.revoke_google_token(credential)
    session.delete(user)
    session.commit()
    return Message(message="User deleted successfully")


# Enough to cover any realistic account without pulling on forever; the
# picker filters client-side, so what isn't fetched can't be found.
MAX_GITHUB_REPO_PAGES = 5


@router.get("/user/github/repos")
def get_user_github_repos(
    session: SessionDep,
    current_user: CurrentUser,
    per_page: int = 100,
    page: int | None = None,
    # Repos the user merely collaborates on are excluded, and not only to
    # cut noise: creating a project for one fails, since project creation
    # allows your own repos and your orgs' repos and nothing else. Listing
    # them would be offering choices that can't work.
    affiliation: str = "owner,organization_member",
    # GitHub sorts by full_name when asked for nothing, so the first page is
    # whatever happens to start with "a". Recently touched is what someone
    # bringing an in-progress project over is looking for.
    sort: Literal["updated", "created", "pushed", "full_name"] = "updated",
    # A name search across everything the user owns or belongs to, for
    # accounts with more repos than the listing cap reaches.
    search: str | None = None,
) -> list[dict[str, Any]]:
    """List the GitHub repos this user could create a project for.

    Pages through to the cap when no page is given, since callers filter the
    list themselves and can only filter what they were sent.
    """
    # See https://docs.github.com/en/rest/repos/repos?apiVersion=2022-11-28#list-repositories-for-the-authenticated-user
    access_token = users.get_github_token(session=session, user=current_user)
    url = "https://api.github.com/user/repos"
    headers = {"Authorization": f"Bearer {access_token}"}
    if search and search.strip():
        # Several user:/org: qualifiers are ORed by GitHub search, so one
        # query covers the user's own repos and every org they belong to
        orgs_resp = requests.get(
            "https://api.github.com/user/orgs",
            headers=headers,
            params=dict(per_page=100),
        )
        org_logins = (
            [o["login"] for o in orgs_resp.json()]
            if orgs_resp.status_code == 200
            else []
        )
        scope = " ".join(
            [f"user:{current_user.github_username}"]
            + [f"org:{o}" for o in org_logins]
        )
        term = " ".join(search.split())
        search_resp = requests.get(
            "https://api.github.com/search/repositories",
            headers=headers,
            params=dict(
                q=f"{term} in:name {scope}",
                sort="updated",
                order="desc",
                per_page=min(per_page, 100),
            ),
        )
        if search_resp.status_code != 200:
            raise HTTPException(
                400, f"GitHub search failed: {search_resp.text}"
            )
        items: list[dict[str, Any]] = search_resp.json().get("items", [])
        return items

    def fetch(page_number: int) -> list[dict[str, Any]]:
        resp = requests.get(
            url,
            headers=headers,
            params=dict(
                page=page_number,
                per_page=per_page,
                affiliation=affiliation,
                sort=sort,
            ),
        )
        if resp.status_code != 200:
            raise HTTPException(400, f"GitHub request failed: {resp.text}")
        result: list[dict[str, Any]] = resp.json()
        return result

    if page is not None:
        return fetch(page)
    repos: list[dict[str, Any]] = []
    for page_number in range(1, MAX_GITHUB_REPO_PAGES + 1):
        batch = fetch(page_number)
        repos.extend(batch)
        if len(batch) < per_page:
            break
    return repos


@router.put("/user/subscription")
def put_user_subscription(
    req: SubscriptionUpdate, current_user: CurrentUser, session: SessionDep
) -> UpdateSubscriptionResponse:
    current_subscription = current_user.subscription
    plan_id = PLAN_IDS[req.plan_name]
    discount_code = None
    period_months = 1 if req.period == "monthly" else 12
    if req.discount_code is not None:
        try:
            discount_code = session.get(DiscountCode, req.discount_code)
            if (
                discount_code is not None
                and discount_code.redeemed is not None
            ):
                raise HTTPException(
                    400, "Discount code has already been redeemed"
                )
        except DataError:
            logger.info("User provided invalid discount code")
    if discount_code is not None:
        price = discount_code.price
        months = discount_code.months % 12
        years = months // 12
        today = utcnow().date()
        paid_until = datetime(
            today.year + years, today.month + months, today.day
        )
        discount_code.redeemed = utcnow()
        discount_code.redeemed_by_user_id = current_user.id
    else:
        price = get_monthly_price(req.plan_name, period=req.period)
        paid_until = None
    new_subscription = UserSubscription(
        user_id=current_user.id,
        period_months=period_months,
        plan_id=plan_id,
        price=price,
        paid_until=paid_until,
    )
    # If we're not making any change to the subscription, we can return
    if current_subscription is not None and (
        new_subscription.period_months == current_subscription.period_months
        and new_subscription.plan_id == current_subscription.plan_id
        and new_subscription.price == current_subscription.price
        and new_subscription.paid_until == current_subscription.paid_until
    ):
        return UpdateSubscriptionResponse(
            subscription=current_subscription,
            stripe_session_client_secret=None,
        )
    session_secret = None
    stripe_changing = (
        current_subscription is not None
        and (
            new_subscription.period_months
            != current_subscription.period_months
            or new_subscription.plan_id != current_subscription.plan_id
            or new_subscription.price != current_subscription.price
            or new_subscription.paid_until != current_subscription.paid_until
        )
    ) or (current_subscription is None and price > 0)
    if stripe_changing:
        # We need to setup payment stuff in Stripe
        customer = app.stripe.get_or_create_user_customer(current_user)
        # If the user already has any subscriptions, under any of their
        # customers, update them
        stripe_subs = [
            sub
            for cust in app.stripe.get_user_customers(current_user)
            for sub in app.stripe.get_customer_subscriptions(
                cust.id, status="active"
            )
        ]
        # Filter down for subscriptions without orgs in them
        stripe_subs = [s for s in stripe_subs if not s.metadata.get("org_id")]
        if len(stripe_subs) > 1:
            raise HTTPException(400, "User has multiple active subscriptions")
        # Get the Stripe price object for this plan
        stripe_price = app.stripe.get_price(plan_id=plan_id, period=req.period)
        if stripe_price is None and price > 0:
            raise HTTPException(400, "Stripe price not found")
        # If we have an active stripe subscription, update it
        if stripe_subs:
            stripe_sub = stripe_subs[0]
            # Update the subscription if price isn't zero
            if price > 0:
                app.stripe.update_subscription(
                    subscription_id=stripe_sub.id,
                    items=[
                        {
                            "id": stripe_sub["items"]["data"][0]["id"],
                            "price": stripe_price.id,  # type: ignore
                        },
                    ],
                    metadata=dict(user_id=current_user.id, plan_id=plan_id),
                )
                new_subscription.processor_price_id = stripe_price.id
                new_subscription.processor = "stripe"
            else:
                app.stripe.cancel_subscription(stripe_sub.id)
                new_subscription.processor = None
                new_subscription.processor_price_id = None
            session_secret = None
        elif price > 0:
            stripe_session = app.stripe.stripe.checkout.Session.create(
                client_reference_id=str(current_user.id),
                customer=customer.id,
                mode="subscription",
                line_items=[dict(price=stripe_price.id, quantity=1)],  # type: ignore
                ui_mode="embedded",
                return_url=settings.frontend_host,
                subscription_data={
                    "metadata": {
                        "user_id": current_user.id,
                        "plan_id": plan_id,
                    }
                },  # type: ignore
            )
            session_secret = stripe_session.client_secret
            new_subscription.processor_price_id = stripe_price.id
            new_subscription.processor = "stripe"
    current_user.subscription = new_subscription
    session.commit()
    session.refresh(current_user.subscription)
    return UpdateSubscriptionResponse(
        subscription=current_user.subscription,
        stripe_session_client_secret=session_secret,
    )


@router.get("/user/tokens")
def get_user_tokens(
    session: SessionDep,
    current_user: CurrentUser,
    is_active: bool | None = None,
) -> Sequence[UserTokenPublic]:
    query = select(UserToken).where(UserToken.user_id == current_user.id)
    if is_active is not None:
        query = query.where(UserToken.is_active == is_active)
    query = query.order_by(UserToken.created.desc())  # type: ignore
    tokens = session.exec(query).fetchall()
    return tokens


class TokenPost(BaseModel):
    expires_days: int = Field(ge=1, le=(365 * 3))
    scope: Literal["dvc"] | None
    description: str | None = None


class TokenResp(UserTokenPublic, Token):
    pass


@router.post("/user/tokens", dependencies=[NoMachineSessionToken])
def post_user_token(
    session: SessionDep,
    current_user: CurrentUser,
    access_token: TokenDep,
    req: TokenPost,
) -> TokenResp:
    """Create a personal access token.

    A full one takes a signed-in session, so a token can't mint more of
    itself, while one scoped to DVC, which the CLI makes, doesn't. Neither
    can be made with a linked machine's session token, which would then
    outlive it.
    """
    if req.scope is None:
        get_current_session(session, access_token)
    # One made with a machine's CLI token is the machine's too, so revoking
    # the machine revokes it
    machine_id = None
    if access_token.startswith("ckp_"):
        caller = session.exec(
            select(UserToken).where(
                UserToken.selector == access_token[4:PAT_SELECTOR_END_CHAR_IDX]
            )
        ).first()
        if caller is not None:
            machine_id = caller.machine_id
    # Generate a random token and hash it
    # Prepend 'ckp_' to indicate it's a Calkit user personal access token
    selector = secrets.token_hex(PAT_SELECTOR_LENGTH_BYTES)
    verifier = secrets.token_hex(PAT_VERIFIER_LENGTH_BYTES)
    token_str = f"ckp_{selector}{verifier}"
    hashed_verifier = hash_token_verifier(verifier)
    token = UserToken(
        user_id=current_user.id,
        expires=utcnow() + timedelta(days=req.expires_days),
        scope=req.scope,
        is_active=True,
        selector=selector,
        hashed_verifier=hashed_verifier,
        description=req.description,
        machine_id=machine_id,
    )
    session.add(token)
    session.commit()
    session.refresh(token)
    mixpanel.user_created_new_token(
        current_user, scope=req.scope, expires_days=req.expires_days
    )
    return TokenResp.model_validate(token, update=dict(access_token=token_str))


class TokenPatch(BaseModel):
    is_active: bool


@router.patch("/user/tokens/{token_id}")
def patch_user_token(
    session: SessionDep,
    current_user: CurrentUser,
    access_token: TokenDep,
    token_id: uuid.UUID,
    req: TokenPatch,
) -> UserTokenPublic:
    token = session.get(UserToken, token_id)
    if token is None:
        raise HTTPException(404)
    if token.user_id != current_user.id:
        raise HTTPException(403, "Not your token")
    # Turning one back on takes a signed-in session, since it may have been
    # turned off for leaking, and a machine's stay off, since they're turned
    # off when it's revoked or issued a new one
    if req.is_active and not token.is_active:
        get_current_session(session, access_token)
        if token.machine_id is not None:
            raise HTTPException(409, "A machine's token can't be turned on")
    token.is_active = req.is_active
    session.commit()
    session.refresh(token)
    return token


@router.delete("/user/tokens/{token_id}")
def delete_user_token(
    session: SessionDep, current_user: CurrentUser, token_id: uuid.UUID
) -> Message:
    token = session.get(UserToken, token_id)
    if token is None:
        raise HTTPException(404)
    if token.user_id != current_user.id:
        raise HTTPException(403, "Not your token")
    session.delete(token)
    session.commit()
    return Message(message="Token deleted successfully")


class GitHubInstallations(BaseModel):
    total_count: int
    installations: list[dict]


@router.get("/user/github-app-installations")
def get_user_github_app_installations(
    session: SessionDep, current_user: CurrentUser
) -> GitHubInstallations:
    token = users.get_github_token(session=session, user=current_user)
    url = "https://api.github.com/user/installations"
    logger.info(f"Making request to: {url}")
    headers = {"Authorization": f"Bearer {token}"}
    resp = requests.get(url, headers=headers)
    logger.info(f"Response status code from GitHub: {resp.status_code}")
    if resp.status_code != 200:
        raise HTTPException(
            resp.status_code, "Could not fetch GitHub installations"
        )
    resp_json = resp.json()
    n = resp_json["total_count"]
    accounts = [i["account"]["login"] for i in resp_json["installations"]]
    logger.info(f"User {current_user.email} has {n} installations: {accounts}")
    return GitHubInstallations.model_validate(resp_json)


class ConnectedAccounts(BaseModel):
    github: bool
    zenodo: bool
    # Either Overleaf credential, and which ones, since a Git token and a
    # browser session are saved and replaced separately
    overleaf: bool
    overleaf_token: bool = False
    overleaf_session: bool = False
    google: bool
    zotero: bool
    huggingface: bool = False
    box: bool = False
    caltechdata: bool = False
    # Which account each connected service is, where known, e.g., a username
    # or email, by provider
    account_names: dict[str, str] = {}
    # Whether a Calkit CLI has ever authenticated as this user, which is the
    # only reliable way to know the CLI is installed: the local server it
    # would otherwise be detected by is usually not running.
    cli: bool = False


@router.get("/user/connected-accounts")
def get_user_connected_accounts(
    session: SessionDep, current_user: CurrentUser
) -> ConnectedAccounts:
    # For OAuth providers, actually validate tokens work
    # (triggers refresh/cleanup)
    github_connected = False
    try:
        users.get_github_token(session=session, user=current_user)
        github_connected = True
    except HTTPException:
        pass
    invenio_connected = {}
    for service in get_args(calkit.invenio.ServiceName):
        try:
            users.get_invenio_token(
                session=session, user=current_user, service=service
            )
            invenio_connected[service] = True
        except HTTPException as e:
            # An outage doesn't mean the account was disconnected
            invenio_connected[service] = e.status_code == 503
    # Signing in with Google gives a token too, but only for signing in, so
    # Google counts as connected once it can reach Drive
    google_connected = False
    try:
        users.get_google_token(session=session, user=current_user)
        google_connected = users.GOOGLE_DRIVE_SCOPE in users.get_google_scopes(
            session=session, user=current_user
        )
    except HTTPException:
        pass
    # Overleaf doesn't have refresh logic, just check if credential exists
    overleaf_token = (
        current_user.get_external_credential(provider="overleaf") is not None
        or current_user.overleaf_token is not None
    )
    overleaf_session = (
        users.get_overleaf_session_credential(
            session=session, user=current_user
        )
        is not None
    )
    # Zotero API keys don't expire, so there's nothing to refresh
    zotero_cred = current_user.get_external_credential(provider="zotero")
    # Two ways a CLI can be authenticated: the device flow, which leaves a
    # labeled refresh token, and a personal access token, which only counts
    # once something has actually authenticated with it.
    cli_connected = (
        session.exec(
            select(func.count())
            .select_from(RefreshToken)
            .where(
                RefreshToken.user_id == current_user.id,
                col(RefreshToken.description).startswith(
                    CLI_LOGIN_DESCRIPTION
                ),
            )
        ).one()
        > 0
        or session.exec(
            select(func.count())
            .select_from(UserToken)
            .where(
                UserToken.user_id == current_user.id,
                col(UserToken.last_used).is_not(None),
            )
        ).one()
        > 0
    )
    huggingface_connected = False
    try:
        users.get_huggingface_token(session=session, user=current_user)
        huggingface_connected = True
    except HTTPException as e:
        # An outage doesn't mean the account was disconnected
        huggingface_connected = e.status_code == 503
    box_connected = False
    try:
        users.get_box_token(session=session, user=current_user)
        box_connected = True
    except HTTPException as e:
        box_connected = e.status_code == 503
    account_names = {}
    if github_connected and current_user.github_username:
        account_names["github"] = current_user.github_username
    for provider, connected in (
        ("google", google_connected),
        ("huggingface", huggingface_connected),
        ("box", box_connected),
        *invenio_connected.items(),
        ("zotero", zotero_cred is not None),
    ):
        credential = current_user.get_external_credential(provider=provider)
        if not connected or credential is None:
            continue
        metadata = credential.metadata_json or {}
        name = metadata.get("login") or metadata.get("username")
        name = name or credential.provider_account_id
        # Since one may be at a university, for example
        if metadata.get("enterprise"):
            name = f"{name} ({metadata['enterprise']})"
        if name:
            account_names[provider] = str(name)
    return ConnectedAccounts(
        github=github_connected,
        zenodo=invenio_connected["zenodo"],
        overleaf=overleaf_token or overleaf_session,
        overleaf_token=overleaf_token,
        overleaf_session=overleaf_session,
        google=google_connected,
        zotero=zotero_cred is not None,
        huggingface=huggingface_connected,
        box=box_connected,
        caltechdata=invenio_connected["caltechdata"],
        account_names=account_names,
        cli=cli_connected,
    )


def get_invenio_token_resp(
    service: calkit.invenio.ServiceName, req: "OAuthCodeExchange"
) -> dict[str, Any]:
    """Get the token response of an InvenioRDM service, e.g., Zenodo, for an
    authorization code.

    It has the keys ``access_token``, ``refresh_token``, ``expires_in``,
    ``token_type``, ``scope``, and ``user``, a dict with the account's ``id``.
    """
    name = calkit.releases.SERVICES[service]["name"]
    client = users.get_invenio_oauth_client(service)
    if client is None:
        raise HTTPException(501, f"{name} isn't configured on this hub")
    client_id, client_secret = client
    try:
        resp = requests.post(
            f"{users.get_invenio_site_url(service)}/oauth/token",
            data=dict(
                client_id=client_id,
                client_secret=client_secret,
                grant_type="authorization_code",
                code=req.code,
                redirect_uri=req.redirect_uri,
            ),
            timeout=15,
        )
    except requests.RequestException as e:
        logger.error(f"Failed to reach {name}: {e}")
        raise HTTPException(503, f"{name} unavailable") from e
    logger.info(f"{name} response status code: {resp.status_code}")
    # Only what the service says went wrong is passed on, since anything
    # else it answers with may be a page, e.g., from in front of it
    try:
        token_resp = resp.json()
    except ValueError:
        token_resp = None
    if resp.status_code >= 500 or not isinstance(token_resp, dict):
        logger.error(f"{name} auth failed: {resp.status_code}")
        raise HTTPException(503, f"{name} unavailable")
    if resp.status_code != 200:
        error_msg = str(
            token_resp.get("error_description")
            or token_resp.get("error")
            or f"{name} refused the connection"
        )
        logger.error(f"{name} auth failed: {error_msg}")
        raise HTTPException(400, error_msg)
    return token_resp


@router.post("/user/zenodo-auth")
def post_user_zenodo_auth(
    session: SessionDep,
    current_user: CurrentUser,
    req: "OAuthCodeExchange",
) -> Message:
    logger.info(f"Received Zenodo auth request for user {current_user.email}")
    token_resp = get_invenio_token_resp("zenodo", req)
    zenodo_user_id = token_resp["user"]["id"]
    current_user.zenodo_user_id = zenodo_user_id
    logger.info(f"Setting Zenodo user ID as {zenodo_user_id}")
    session.commit()
    logger.info("Saving Zenodo token")
    users.save_invenio_token(
        session=session, user=current_user, service="zenodo", resp=token_resp
    )
    return Message(message="success")


class CaltechDataAuthStartRequest(BaseModel):
    # Generated and checked by the browser, for CSRF protection
    state: str


class CaltechDataAuthStart(BaseModel):
    authorize_url: str
    redirect_uri: str


@router.post("/user/caltechdata-auth/start")
def post_user_caltechdata_auth_start(
    current_user: CurrentUser, req: CaltechDataAuthStartRequest
) -> CaltechDataAuthStart:
    """Get the URL to send the user to for connecting CaltechDATA.

    It's built here since the client ID is only configured on the backend.
    """
    client = users.get_invenio_oauth_client("caltechdata")
    if client is None:
        raise HTTPException(501, "CaltechDATA isn't configured on this hub")
    client_id, _ = client
    redirect_uri = f"{settings.frontend_host.rstrip('/')}/auth/caltechdata"
    params = urllib.parse.urlencode(
        dict(
            client_id=client_id,
            redirect_uri=redirect_uri,
            scope=calkit.invenio.OAUTH_SCOPES["caltechdata"],
            state=req.state,
            response_type="code",
        )
    )
    site_url = users.get_invenio_site_url("caltechdata")
    return CaltechDataAuthStart(
        authorize_url=f"{site_url}/oauth/authorize?{params}",
        redirect_uri=redirect_uri,
    )


@router.post("/user/caltechdata-auth")
def post_user_caltechdata_auth(
    session: SessionDep,
    current_user: CurrentUser,
    req: "OAuthCodeExchange",
) -> Message:
    """Connect CaltechDATA using an authorization code."""
    token_resp = get_invenio_token_resp("caltechdata", req)
    first = (
        users.get_external_credential(
            session=session, user=current_user, provider="caltechdata"
        )
        is None
    )
    users.save_invenio_token(
        session=session,
        user=current_user,
        service="caltechdata",
        resp=token_resp,
    )
    mixpanel.user_connected_caltechdata(current_user, first=first)
    return Message(message="success")


class ExternalTokenResponse(BaseModel):
    access_token: str


class InvenioTokenResponse(ExternalTokenResponse):
    # The API of the instance the token is for, the only one it works on
    base_url: str


@router.get("/user/zenodo-token", dependencies=[NoMachineSessionToken])
def get_user_zenodo_token(
    session: SessionDep, current_user: CurrentUser
) -> InvenioTokenResponse:
    token = users.get_invenio_token(
        session=session, user=current_user, service="zenodo"
    )
    return InvenioTokenResponse(
        access_token=token,
        base_url=f"{users.get_invenio_site_url('zenodo')}/api",
    )


@router.get("/user/caltechdata-token", dependencies=[NoMachineSessionToken])
def get_user_caltechdata_token(
    session: SessionDep, current_user: CurrentUser
) -> InvenioTokenResponse:
    if users.get_invenio_oauth_client("caltechdata") is None:
        raise HTTPException(501, "CaltechDATA isn't configured on this hub")
    try:
        token = users.get_invenio_token(
            session=session, user=current_user, service="caltechdata"
        )
    except HTTPException as e:
        # Not 401, which the CLI takes as its own login to the hub having
        # failed, and so logs in again
        if e.status_code == 401:
            raise HTTPException(409, e.detail) from e
        raise
    return InvenioTokenResponse(
        access_token=token,
        base_url=f"{users.get_invenio_site_url('caltechdata')}/api",
    )


@router.get("/user/github-token", dependencies=[NoMachineSessionToken])
def get_user_github_token(
    session: SessionDep, current_user: CurrentUser
) -> ExternalTokenResponse:
    token = users.get_github_token(session=session, user=current_user)
    return ExternalTokenResponse(access_token=token)


class TokenPut(BaseModel):
    token: str
    expires: datetime | None = None


class OAuthCodeExchange(BaseModel):
    code: str
    redirect_uri: str


class HuggingFaceAuthStartRequest(BaseModel):
    # Generated and checked by the browser, for CSRF protection
    state: str


class HuggingFaceAuthStart(BaseModel):
    authorize_url: str
    redirect_uri: str


# Enough to create buckets
HF_OAUTH_SCOPES = "openid profile manage-repos"


@router.post("/user/huggingface-auth/start")
def post_user_huggingface_auth_start(
    current_user: CurrentUser, req: HuggingFaceAuthStartRequest
) -> HuggingFaceAuthStart:
    """Get the URL to send the user to for connecting Hugging Face.

    It's built here since the client ID is only configured on the backend.
    """
    if not settings.HF_CLIENT_ID:
        raise HTTPException(501, "Hugging Face isn't configured on this hub")
    redirect_uri = f"{settings.frontend_host.rstrip('/')}/auth/huggingface"
    params = urllib.parse.urlencode(
        dict(
            client_id=settings.HF_CLIENT_ID,
            redirect_uri=redirect_uri,
            scope=HF_OAUTH_SCOPES,
            state=req.state,
            response_type="code",
        )
    )
    return HuggingFaceAuthStart(
        authorize_url=f"https://huggingface.co/oauth/authorize?{params}",
        redirect_uri=redirect_uri,
    )


@router.post("/user/huggingface-auth")
def post_user_huggingface_auth(
    session: SessionDep,
    current_user: CurrentUser,
    req: OAuthCodeExchange,
) -> Message:
    """Connect Hugging Face using an authorization code."""
    if not settings.HF_CLIENT_ID or not settings.HF_CLIENT_SECRET:
        raise HTTPException(501, "Hugging Face isn't configured on this hub")
    resp = requests.post(
        users.HF_TOKEN_URL,
        data=dict(
            grant_type="authorization_code",
            code=req.code,
            redirect_uri=req.redirect_uri,
        ),
        auth=(settings.HF_CLIENT_ID, settings.HF_CLIENT_SECRET),
        timeout=15,
    )
    if resp.status_code != 200:
        logger.error(
            f"Hugging Face auth failed: {resp.status_code} {resp.text[:200]}"
        )
        raise HTTPException(400, "Failed to authenticate with Hugging Face")
    first = (
        users.get_external_credential(
            session=session, user=current_user, provider="huggingface"
        )
        is None
    )
    users.save_huggingface_token(
        session=session,
        user=current_user,
        hf_resp=resp.json(),
        new_login=True,
    )
    mixpanel.user_connected_huggingface(current_user, first=first)
    return Message(message="success")


class HuggingFaceAccount(BaseModel):
    username: str | None
    # Namespaces the user granted access to, where storage can be created
    orgs: list[str]


@router.get("/user/huggingface-account")
def get_user_huggingface_account(
    session: SessionDep, current_user: CurrentUser
) -> HuggingFaceAccount:
    # Validates, and refreshes if needed
    users.get_huggingface_token(session=session, user=current_user)
    credential = current_user.get_external_credential(provider="huggingface")
    assert credential is not None
    return HuggingFaceAccount(
        username=credential.provider_account_id,
        orgs=(credential.metadata_json or {}).get("orgs", []),
    )


class BoxAuthStartRequest(BaseModel):
    # Generated and checked by the browser, for CSRF protection
    state: str


class BoxAuthStart(BaseModel):
    authorize_url: str
    redirect_uri: str


# Box has no scope limited to one folder; clients only get tokens downscoped
# to their project's
BOX_OAUTH_SCOPES = "root_readwrite"


@router.post("/user/box-auth/start")
def post_user_box_auth_start(
    current_user: CurrentUser, req: BoxAuthStartRequest
) -> BoxAuthStart:
    """Get the URL to send the user to for connecting Box.

    It's built here since the client ID is only configured on the backend.
    """
    if not settings.BOX_CLIENT_ID:
        raise HTTPException(501, "Box isn't configured on this hub")
    redirect_uri = f"{settings.frontend_host.rstrip('/')}/auth/box"
    params = urllib.parse.urlencode(
        dict(
            client_id=settings.BOX_CLIENT_ID,
            redirect_uri=redirect_uri,
            scope=BOX_OAUTH_SCOPES,
            state=req.state,
            response_type="code",
        )
    )
    return BoxAuthStart(
        authorize_url=f"https://account.box.com/api/oauth2/authorize?{params}",
        redirect_uri=redirect_uri,
    )


@router.post("/user/box-auth")
def post_user_box_auth(
    session: SessionDep,
    current_user: CurrentUser,
    req: OAuthCodeExchange,
) -> Message:
    """Connect Box using an authorization code."""
    if not settings.BOX_CLIENT_ID or not settings.BOX_CLIENT_SECRET:
        raise HTTPException(501, "Box isn't configured on this hub")
    resp = requests.post(
        users.BOX_TOKEN_URL,
        data=dict(
            grant_type="authorization_code",
            code=req.code,
            redirect_uri=req.redirect_uri,
            client_id=settings.BOX_CLIENT_ID,
            client_secret=settings.BOX_CLIENT_SECRET,
        ),
        timeout=15,
    )
    if resp.status_code != 200:
        logger.error(f"Box auth failed: {resp.status_code} {resp.text[:200]}")
        raise HTTPException(400, "Failed to authenticate with Box")
    first = (
        users.get_external_credential(
            session=session, user=current_user, provider="box"
        )
        is None
    )
    users.save_box_token(
        session=session,
        user=current_user,
        box_resp=resp.json(),
        new_login=True,
    )
    mixpanel.user_connected_box(current_user, first=first)
    return Message(message="success")


@router.put("/user/overleaf-token")
def put_user_overleaf_token(
    req: TokenPut, session: SessionDep, current_user: CurrentUser
) -> Message:
    """Update the current user's Overleaf token."""
    if not req.token.startswith("olp_"):
        raise HTTPException(422, "Overleaf tokens start with 'olp_'")
    users.save_overleaf_token(
        session=session,
        user=current_user,
        token=req.token,
        expires=req.expires,
    )
    return Message(message="Token saved successfully")


class OverleafSessionPut(BaseModel):
    session: str


class OverleafSessionResponse(BaseModel):
    session: str


@router.put("/user/overleaf-session")
def put_user_overleaf_session(
    req: OverleafSessionPut, session: SessionDep, current_user: CurrentUser
) -> Message:
    """Save the current user's Overleaf browser session, for syncing
    without Overleaf Premium.
    """
    try:
        WebClient(req.session).csrf_token
    except AuthError:
        raise HTTPException(422, "Overleaf didn't accept that session")
    except Exception as e:
        logger.warning(f"Could not check Overleaf session: {e}")
        raise HTTPException(502, "Could not reach Overleaf")
    users.save_overleaf_session(
        session=session, user=current_user, cookie=req.session
    )
    return Message(message="Session saved successfully")


@router.get("/user/overleaf-session")
def get_user_overleaf_session(
    session: SessionDep, current_user: CurrentUser
) -> OverleafSessionResponse:
    return OverleafSessionResponse(
        session=users.get_overleaf_session(session=session, user=current_user)
    )


class GooglePresentationPost(BaseModel):
    title: str


@router.post("/user/google/presentations")
def post_user_google_presentation(
    req: GooglePresentationPost,
    session: SessionDep,
    current_user: CurrentUser,
) -> GoogleFile:
    """Create a Google Slides presentation in the user's Google Drive."""
    client = users.get_google_client(session=session, user=current_user)
    try:
        info = client.create_presentation(req.title)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    mixpanel.user_created_google_slides_presentation(current_user)
    return GoogleFile.model_validate(info)


class GooglePicker(BaseModel):
    # The user's token, which only reaches files Calkit made or that were
    # selected for it, so the picker can show their Drive
    access_token: str
    api_key: str
    app_id: str


@router.get("/user/google/picker")
def get_user_google_picker(
    session: SessionDep, current_user: CurrentUser
) -> GooglePicker:
    """Get what Google's file picker needs to let the user select files in
    their Drive for Calkit to open.
    """
    if not settings.GOOGLE_PICKER_API_KEY:
        raise HTTPException(503, "Google's file picker isn't set up")
    users.get_google_client(session=session, user=current_user)
    return GooglePicker(
        access_token=users.get_google_token(
            session=session, user=current_user
        ),
        api_key=settings.GOOGLE_PICKER_API_KEY,
        # The Cloud project's number, which starts its OAuth client ID
        app_id=settings.GOOGLE_CLIENT_ID.split("-")[0],
    )


@router.get("/user/google/files/{file_id}")
def get_user_google_file(
    file_id: str, session: SessionDep, current_user: CurrentUser
) -> GoogleFile:
    """Get a Google Workspace file's title and kind, and when it was last
    edited.
    """
    client = users.get_google_client(session=session, user=current_user)
    try:
        info = client.get_file_info(file_id)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return GoogleFile.model_validate(info)


@router.post("/user/google/files/{file_id}/figures")
def post_user_google_presentation_figure(
    file_id: str,
    path: str,
    file: Annotated[UploadFile, File()],
    session: SessionDep,
    current_user: CurrentUser,
    project: str | None = None,
) -> GoogleFigurePut:
    """Put the latest version of a project figure in a Google Slides
    presentation, replacing the images linked to its path, and linking a
    new one to the ``project`` given, e.g., 'calkit://calkit.io/alice/wake'.
    """
    resp = users.put_google_slides_figure(
        lambda: users.get_google_client(session=session, user=current_user),
        file_id,
        path,
        file.file.read(),
        project,
    )
    return GoogleFigurePut.model_validate(resp)


@router.get("/user/google/files/{file_id}/slides")
def get_user_google_presentation_slides(
    file_id: str, session: SessionDep, current_user: CurrentUser
) -> GoogleSlides:
    """Get a Google Slides presentation's slides, in order, with what's
    drawn on each, for exporting them as figures.
    """
    client = users.get_google_client(session=session, user=current_user)
    try:
        slides = client.get_slides(file_id)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return GoogleSlides.model_validate(slides)


@router.post("/user/google/files/{file_id}/slide-tags")
def post_user_google_presentation_slide_tags(
    file_id: str,
    req: GoogleSlideTagsPost,
    session: SessionDep,
    current_user: CurrentUser,
) -> GoogleSlideTagsResponse:
    """Say in slides' speaker notes which figures they're exported to,
    given slide IDs by figure path.
    """
    client = users.get_google_client(session=session, user=current_user)
    try:
        tagged = client.tag_slides(file_id, req.tags)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return GoogleSlideTagsResponse(tagged=tagged)


@router.get("/user/google/files/{file_id}/components")
def get_user_google_presentation_components(
    file_id: str,
    session: SessionDep,
    current_user: CurrentUser,
    kinds: Annotated[list[GoogleComponentKind] | None, Query()] = None,
) -> list[GoogleComponent]:
    """Get the project components of ``kinds`` a Google Slides presentation
    shows, or its figures, values, and tables, which released CLIs know.
    """
    client = users.get_google_client(session=session, user=current_user)
    try:
        components = client.get_components(
            file_id, kinds or ("figure", "value", "table")
        )
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return [GoogleComponent.model_validate(c) for c in components]


@router.put("/user/google/files/{file_id}/components")
def put_user_google_presentation_components(
    file_id: str,
    req: GoogleComponentsPut,
    session: SessionDep,
    current_user: CurrentUser,
) -> GoogleComponentsPutResponse:
    """Put the latest values and tables in the text boxes and tables of a
    Google Slides presentation tagged with them.
    """
    client = users.get_google_client(session=session, user=current_user)
    try:
        resp = client.put_components(
            file_id, values=req.values, tables=req.tables
        )
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return GoogleComponentsPutResponse.model_validate(resp)


@router.get("/user/google/docs/{file_id}")
def get_user_google_document(
    file_id: str, session: SessionDep, current_user: CurrentUser
) -> GoogleDocument:
    """Get what's in a Google Docs document and where, for editing it."""
    client = users.get_google_client(session=session, user=current_user)
    try:
        document = client.get_document(file_id)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return GoogleDocument.model_validate(document)


@router.get("/user/google/docs/{file_id}/comments")
def get_user_google_document_comments(
    file_id: str, session: SessionDep, current_user: CurrentUser
) -> list[GoogleDocumentComment]:
    """Get a Google Docs document's comment threads, including those on text
    that's since been removed, which its exports leave out.
    """
    client = users.get_google_client(session=session, user=current_user)
    try:
        comments = client.get_comments(file_id)
    except calkit.google.GoogleError as e:
        users.raise_google_error(e)
    return [GoogleDocumentComment.model_validate(c) for c in comments]


@router.post("/user/google/docs/{file_id}/edits")
def post_user_google_document_edits(
    file_id: str,
    req: GoogleDocumentEditsPost,
    session: SessionDep,
    current_user: CurrentUser,
) -> GoogleFile:
    """Edit a Google Docs document, unless someone else has since the
    revision the edits are for.
    """
    info = users.edit_google_document(
        lambda: users.get_google_client(session=session, user=current_user),
        file_id,
        req,
    )
    return GoogleFile.model_validate(info)


@router.get("/user/google/files/{file_id}/export")
def get_user_google_file_export(
    file_id: str,
    format: str,
    session: SessionDep,
    current_user: CurrentUser,
) -> Response:
    """Export a Google Workspace file, e.g., a drawing as a PNG, given the
    extension to export it to.
    """
    client = users.get_google_client(session=session, user=current_user)
    return users.get_google_file_export(client, file_id, format)


@router.post("/user/google-auth")
def post_user_google_auth(
    session: SessionDep,
    current_user: CurrentUser,
    req: OAuthCodeExchange,
) -> Message:
    """Authenticate with Google using authorization code."""
    logger.info(f"Received Google auth request for user {current_user.email}")
    body = dict(
        client_id=settings.GOOGLE_CLIENT_ID,
        client_secret=settings.GOOGLE_CLIENT_SECRET,
        grant_type="authorization_code",
        code=req.code,
        redirect_uri=req.redirect_uri,
    )
    url = "https://oauth2.googleapis.com/token"
    resp = requests.post(url, data=body)
    logger.info(f"Google response status code: {resp.status_code}")
    if resp.status_code != 200:
        try:
            error_data = resp.json()
            msg = error_data.get("error_description", "Failed to authenticate")
        except Exception:
            msg = "Failed to authenticate with Google"
        logger.error(f"Google auth failed: {msg}")
        raise HTTPException(resp.status_code, msg)
    google_resp = resp.json()
    logger.info("Saving Google token")
    users.save_google_token(
        session=session, user=current_user, google_resp=google_resp
    )
    return Message(message="success")


@router.post("/user/github-auth")
def post_user_github_auth(
    session: SessionDep,
    current_user: SessionUser,
    req: OAuthCodeExchange,
) -> Message:
    """Link a GitHub account to the signed-in user.

    This is how an account created some other way (Google, email) gains a
    GitHub identity; logging in through GitHub is a separate flow that
    resolves an account rather than attaching to one.
    """
    # It takes a signed-in session, not a token, since the GitHub account
    # can then sign in
    logger.info(f"Received GitHub auth request for user {current_user.email}")
    resp = requests.get(
        "https://github.com/login/oauth/access_token",
        # No redirect_uri, matching login_with_github: the authorize
        # request doesn't send one either, so GitHub uses the OAuth app's
        # registered callback and sending it here can only mismatch
        params=dict(
            code=req.code,
            client_id=settings.GH_CLIENT_ID,
            client_secret=settings.GH_CLIENT_SECRET,
        ),
    )
    if resp.status_code != 200:
        raise HTTPException(400, "GitHub authentication failed")
    github_resp = token_resp_text_to_dict(resp.text)
    if "access_token" not in github_resp:
        raise HTTPException(
            400,
            f"GitHub authentication failed: {github_resp.get('error')}",
        )
    gh_user = requests.get(
        "https://api.github.com/user",
        headers={"Authorization": f"Bearer {github_resp['access_token']}"},
    ).json()
    github_username = gh_user.get("login")
    if not github_username:
        raise HTTPException(400, "Could not fetch your GitHub profile")
    github_id = gh_user["id"]
    current_github_id = users.get_github_id(session=session, user=current_user)
    existing = session.exec(
        select(User).join(Account).where(Account.github_id == github_id)
    ).first()
    if existing is None:
        existing = users.get_user_by_github_username(
            session=session, github_username=github_username
        )
        # Their old username, which is now someone else's
        if (
            existing is not None
            and existing.id != current_user.id
            and users.get_github_id(session=session, user=existing)
            not in (None, github_id)
        ):
            users.refresh_github_username(session=session, user=existing)
            existing = None
    if existing is not None and existing.id != current_user.id:
        logger.info(
            f"GitHub account {github_username} already belongs to another user"
        )
        raise HTTPException(
            409,
            (
                f"The GitHub account '{github_username}' is already "
                "connected to a different Calkit account. Sign in to that "
                "account instead, or switch GitHub accounts and try again."
            ),
        )
    current_github_username = current_user.github_username
    if current_github_username is not None and (
        current_github_username != github_username
        if current_github_id is None
        else current_github_id != github_id
    ):
        raise HTTPException(
            400,
            (
                f"This account is already connected to GitHub as "
                f"'{current_github_username}'"
            ),
        )
    users.link_github_account(
        session=session,
        user=current_user,
        github_username=github_username,
        github_id=github_id,
    )
    logger.info(f"Linked GitHub account {github_username}")
    users.save_github_token(
        session=session, user=current_user, github_resp=github_resp
    )
    return Message(message="success")


class ZoteroAuthStart(BaseModel):
    authorize_url: str


@router.post("/user/zotero-auth/start")
def post_user_zotero_auth_start(
    session: SessionDep, current_user: CurrentUser
) -> ZoteroAuthStart:
    """Start the Zotero OAuth 1.0a flow and return where to send the user.

    Zotero requires signed requests, so the authorization URL can't be built in
    the browser like it can for our OAuth 2 providers.
    """
    logger.info(f"Starting Zotero auth for user {current_user.email}")
    callback_uri = f"{settings.frontend_host.rstrip('/')}/auth/zotero"
    request_token = zotero.fetch_request_token(callback_uri=callback_uri)
    users.save_zotero_request_token(
        session=session, user=current_user, request_token=request_token
    )
    authorize_url = zotero.create_authorize_url(
        oauth_token=request_token["oauth_token"]
    )
    return ZoteroAuthStart(authorize_url=authorize_url)


class ZoteroAuthFinish(BaseModel):
    oauth_token: str
    oauth_verifier: str


@router.post("/user/zotero-auth")
def post_user_zotero_auth(
    session: SessionDep, current_user: CurrentUser, req: ZoteroAuthFinish
) -> Message:
    """Finish the Zotero OAuth 1.0a flow, saving the resulting API key."""
    logger.info(f"Received Zotero auth request for user {current_user.email}")
    request_token = users.get_zotero_request_token(
        session=session, user=current_user
    )
    # Leave the stashed token in place on a mismatch, e.g. from a stale tab, so
    # a flow the user still has open elsewhere can finish
    if request_token["oauth_token"] != req.oauth_token:
        logger.error(f"Zotero request token mismatch for {current_user.email}")
        raise HTTPException(400, "Zotero request token mismatch")
    zotero_resp = zotero.fetch_access_token(
        oauth_token=req.oauth_token,
        oauth_token_secret=request_token["oauth_token_secret"],
        oauth_verifier=req.oauth_verifier,
    )
    logger.info("Saving Zotero API key")
    users.save_zotero_api_key(
        session=session, user=current_user, zotero_resp=zotero_resp
    )
    return Message(message="success")


@router.get("/user/overleaf-token", dependencies=[NoMachineSessionToken])
def get_user_overleaf_token(
    session: SessionDep, current_user: CurrentUser
) -> ExternalTokenResponse:
    token = users.get_overleaf_token(session=session, user=current_user)
    return ExternalTokenResponse(access_token=token)


class S3ConnectionPublic(BaseModel):
    name: str
    # Unset for AWS itself
    endpoint_url: str | None
    region: str | None
    access_key_id: str


class S3ConnectionPut(BaseModel):
    endpoint_url: str | None = None
    region: str | None = Field(default=None, max_length=64)
    access_key_id: str = Field(min_length=1, max_length=255)
    secret_access_key: str = Field(min_length=1, max_length=1024)


S3_CONNECTION_NAME_PATTERN = r"^[a-z0-9][a-z0-9-]{1,63}$"


class S3ConnectionPost(S3ConnectionPut):
    name: Annotated[str, StringConstraints(pattern=S3_CONNECTION_NAME_PATTERN)]


def to_s3_connection_public(
    credential: UserExternalCredential,
) -> S3ConnectionPublic:
    metadata = credential.metadata_json or {}
    return S3ConnectionPublic(
        name=credential.label,
        endpoint_url=metadata.get("endpoint_url"),
        region=metadata.get("region"),
        access_key_id=credential.provider_account_id or "",
    )


@router.get("/user/s3-connections")
def get_user_s3_connections(
    session: SessionDep, current_user: CurrentUser
) -> list[S3ConnectionPublic]:
    """Get the current user's S3 connections, without their secrets."""
    credentials = session.exec(
        select(UserExternalCredential)
        .where(
            UserExternalCredential.user_id == current_user.id,
            UserExternalCredential.provider == "s3",
        )
        .order_by(col(UserExternalCredential.label))
    ).all()
    return [to_s3_connection_public(c) for c in credentials]


def save_s3_connection(
    session: Session, user: User, name: str, req: S3ConnectionPut
) -> S3ConnectionPublic:
    """Save keys for S3 or S3-compatible storage as a named connection,
    replacing its keys if it exists.

    Storage using a connection is found at its endpoint, so that can't
    change while there is any.
    """
    endpoint_url = (req.endpoint_url or "").strip().rstrip("/") or None
    if endpoint_url is not None:
        try:
            app.storage.check_s3_endpoint_url(endpoint_url)
        except ValueError as e:
            raise HTTPException(422, str(e))
    existing = users.get_external_credential(
        session=session, user=user, provider="s3", label=name
    )
    if (
        existing is not None
        and (existing.metadata_json or {}).get("endpoint_url") != endpoint_url
        and app.storage.get_credential_resources(
            session, user.id, provider="s3", label=name
        )
    ):
        raise HTTPException(409, "Storage uses this connection's endpoint")
    access_key_id = req.access_key_id.strip()
    credential = users.save_external_credential(
        session=session,
        user=user,
        provider="s3",
        secret_payload=json.dumps(
            {
                "access_key_id": access_key_id,
                "secret_access_key": req.secret_access_key.strip(),
            }
        ),
        credential_type="access-key",
        label=name,
        provider_account_id=access_key_id,
        metadata_json={
            "endpoint_url": endpoint_url,
            "region": (req.region or "").strip() or None,
        },
    )
    mixpanel.user_connected_s3(
        user,
        endpoint_host=(
            str(urllib.parse.urlparse(endpoint_url).hostname)
            if endpoint_url
            else "aws"
        ),
        replaced=existing is not None,
    )
    return to_s3_connection_public(credential)


@router.post("/user/s3-connections")
def post_user_s3_connection(
    req: S3ConnectionPost, session: SessionDep, current_user: CurrentUser
) -> S3ConnectionPublic:
    """Save keys for S3 or S3-compatible storage, e.g., OSN, as a new named
    connection.
    """
    if users.get_external_credential(
        session=session, user=current_user, provider="s3", label=req.name
    ):
        raise HTTPException(409, f"Keys named '{req.name}' already saved")
    return save_s3_connection(session, current_user, req.name, req)


@router.put("/user/s3-connections/{name}")
def put_user_s3_connection(
    name: str,
    req: S3ConnectionPut,
    session: SessionDep,
    current_user: CurrentUser,
) -> S3ConnectionPublic:
    """Replace the keys of an S3 connection."""
    if not users.get_external_credential(
        session=session, user=current_user, provider="s3", label=name
    ):
        raise HTTPException(404, f"S3 connection '{name}' not found")
    return save_s3_connection(session, current_user, name, req)


def disconnect_account(
    session: Session,
    user: User,
    provider: str,
    storage_action: Literal["transfer", "orphan"] | None,
    label: str = "default",
) -> Message:
    """Disconnect an external account by deleting its credential, doing
    ``storage_action`` with any storage it reaches.

    For S3, ``label`` is the name of the connection.
    """
    resources = app.storage.get_credential_resources(
        session, user.id, provider=provider, label=label
    )
    service_name = app.storage.STORAGE_PROVIDER_NAMES.get(provider)
    if (
        service_name is not None
        and app.tasks.get_storage_transfer_status(user.id)[0] == "running"
    ):
        raise HTTPException(
            409, "Transfer to Calkit Hub storage already running"
        )
    if resources and storage_action is None:
        raise HTTPException(
            409, "Storage uses this account; transfer or orphan it"
        )
    if resources:
        assert storage_action is not None
        mixpanel.user_disconnected_with_storage(
            user,
            provider,
            storage_action,
            n_storage=len(resources),
            n_projects=len(
                {
                    p.id
                    for r in resources
                    for p in app.storage.get_resource_projects(session, r)
                }
            ),
        )
    if resources and storage_action == "transfer":
        # Everything has to fit in each owner's plan
        needed: dict[str, float] = {}
        for resource in resources:
            for owner_name, gb in app.storage.get_resource_gb_to_copy(
                session, resource
            ).items():
                needed[owner_name] = needed.get(owner_name, 0) + gb
        for resource in resources:
            account = resource.owner_account
            if account.name not in needed:
                continue
            used = get_storage_usage(account.name)
            limit = get_account_storage_limit(account)
            if used + needed[account.name] > limit:
                raise HTTPException(
                    413,
                    f"{needed[account.name]:.2f} GB from {service_name} "
                    f"won't fit in {account.name}'s Calkit Hub storage "
                    f"({used:.2f} of {limit} GB used)",
                )
        # The job switches each project to the hub's own storage before
        # copying its objects, with reads falling back to the service until
        # then
        if not app.tasks.enqueue_storage_transfer(
            str(user.id), provider, label=label
        ):
            raise HTTPException(503, "Transfers unavailable")
        return Message(
            message=f"Transferring files to Calkit Hub storage; "
            f"{service_name} disconnects when done"
        )
    for resource in resources:
        session.delete(resource)
    credential = users.get_external_credential(
        session=session, user=user, provider=provider, label=label
    )
    if credential:
        if provider == "box":
            users.revoke_box_token(credential)
        elif provider == "google":
            # Nothing can take back what Calkit shared through the account
            # once it's revoked
            linked = session.exec(
                select(ProjectGoogleFile).where(
                    ProjectGoogleFile.user_id == user.id
                )
            ).all()
            app.projects.unlink_google_files(
                session=session, links=list(linked)
            )
            users.revoke_google_token(credential)
        session.delete(credential)
    # Also delete legacy tokens if they exist
    if provider == "zenodo" and user.zenodo_token:
        session.delete(user.zenodo_token)
    elif provider == "overleaf":
        if user.overleaf_token:
            session.delete(user.overleaf_token)
        overleaf_session = users.get_overleaf_session_credential(
            session=session, user=user
        )
        if overleaf_session:
            session.delete(overleaf_session)
    session.commit()
    if provider == "s3":
        return Message(message=f"S3 connection {label} removed")
    name = calkit.releases.SERVICES.get(provider, {}).get("name")
    return Message(
        message=f"{name or provider.capitalize()} account disconnected"
    )


@router.delete("/user/s3-connections/{name}")
def delete_user_s3_connection(
    name: str,
    session: SessionDep,
    current_user: CurrentUser,
    storage_action: Literal["transfer", "orphan"] | None = None,
) -> Message:
    """Remove an S3 connection, doing ``storage_action`` with any storage it
    reaches, as when disconnecting an account.
    """
    if not users.get_external_credential(
        session=session, user=current_user, provider="s3", label=name
    ):
        raise HTTPException(404, f"S3 connection '{name}' not found")
    return disconnect_account(
        session, current_user, "s3", storage_action, label=name
    )


@router.delete("/user/external-credentials/{provider}")
def delete_user_external_credential(
    session: SessionDep,
    current_user: CurrentUser,
    provider: str,
    storage_action: Literal["transfer", "orphan"] | None = None,
) -> Message:
    """Disconnect an external account by deleting its credential.

    Storage reached with the account, e.g., HF buckets, would become
    unreachable, so if there is any, ``storage_action`` says what to do with
    it: ``transfer`` its objects to the hub's own storage first, which
    happens on the worker, with the account disconnected once it's done,
    or ``orphan`` them, i.e., leave them where they are, out of reach of
    their projects. Nothing is deleted from the service either way.
    """
    if provider == "github":
        raise HTTPException(
            403, "Cannot disconnect GitHub as it is your login method"
        )
    if provider == "s3":
        raise HTTPException(404, "Remove S3 connections by name")
    return disconnect_account(session, current_user, provider, storage_action)


@router.get("/user/storage")
def get_user_storage(
    session: SessionDep,
    current_user: CurrentUser,
) -> StorageUsage:
    used = get_storage_usage(owner_name=current_user.account.name)
    if current_user.subscription is None:
        raise HTTPException(404, "User does not have a subscription")
    limit = current_user.subscription.storage_limit
    return StorageUsage(limit_gb=limit, used_gb=used)


@router.get("/user/onboarding-flags")
def get_user_onboarding_flags(
    session: SessionDep, current_user: CurrentUser
) -> OnboardingFlags:
    """Return every onboarding step this user has dismissed or marked done.

    Both checklists come back together because the pages that show them are
    already making several requests, and one small response shared between
    them beats a second round trip per project.
    """
    rows = session.exec(
        select(UserOnboardingFlag).where(
            UserOnboardingFlag.user_id == current_user.id
        )
    ).all()
    account: list[str] = []
    projects: dict[str, list[str]] = {}
    for row in rows:
        if row.project_id is None:
            steps = account
        else:
            steps = projects.setdefault(str(row.project_id), [])
        if row.step not in steps:
            steps.append(row.step)
    # Tips for a first project only belong on the first one, so the page
    # needs to know which that is rather than guessing from a count.
    first_project = session.exec(
        select(Project)
        .where(
            Project.owner_account_id == current_user.account.id,
            app.projects.top_level_clause(),
        )
        .order_by(col(Project.created))
        .limit(1)
    ).first()
    return OnboardingFlags(
        account=account,
        projects=projects,
        first_project_id=first_project.id if first_project else None,
    )


@router.put("/user/onboarding-flags")
def put_user_onboarding_flag(
    req: OnboardingFlagPost, session: SessionDep, current_user: CurrentUser
) -> Message:
    """Dismiss a checklist, or mark a step done that we can't detect."""
    if req.project_id is not None:
        # Checked so a flag can't be attached to a project the user can't
        # see, which would otherwise leak that the project exists. Access
        # lives in get_project, which takes owner and name, so resolve the
        # ID to those rather than reimplementing the checks here.
        project = session.get(Project, req.project_id)
        if project is None:
            raise HTTPException(404, "Project not found")
        app.projects.get_project(
            session=session,
            owner_name=project.owner_account_name,
            project_name=project.address,
            current_user=current_user,
            min_access_level="read",
        )
    existing = session.exec(
        select(UserOnboardingFlag).where(
            UserOnboardingFlag.user_id == current_user.id,
            UserOnboardingFlag.project_id == req.project_id,
            UserOnboardingFlag.step == req.step,
        )
    ).first()
    if existing is not None:
        return Message(message="Success")
    session.add(
        UserOnboardingFlag(
            user_id=current_user.id,
            project_id=req.project_id,
            step=req.step,
        )
    )
    try:
        session.commit()
    except IntegrityError:
        # Two requests for the same flag (a double-click) can both pass the
        # check above, and the unique constraint settles it. Losing that
        # race means the flag is set, which is what was asked for.
        session.rollback()
        return Message(message="Success")
    mixpanel.user_set_onboarding_flag(
        user=current_user,
        step=req.step,
        project_id=str(req.project_id) if req.project_id else None,
        done=True,
    )
    return Message(message="Success")


@router.delete("/user/onboarding-flags")
def delete_user_onboarding_flag(
    session: SessionDep,
    current_user: CurrentUser,
    step: str | None = None,
    project_id: uuid.UUID | None = None,
) -> Message:
    """Undo a dismissal, e.g. to bring a checklist back.

    With no ``step``, every flag the user has goes, on every project: what
    "reset my checklists" means from account settings.
    """
    if step is None:
        rows = session.exec(
            select(UserOnboardingFlag).where(
                UserOnboardingFlag.user_id == current_user.id
            )
        ).all()
        for row in rows:
            session.delete(row)
        session.commit()
        mixpanel.user_reset_onboarding(user=current_user, n_flags=len(rows))
        return Message(message=f"Reset {len(rows)} onboarding flags")
    rows = session.exec(
        select(UserOnboardingFlag).where(
            UserOnboardingFlag.user_id == current_user.id,
            UserOnboardingFlag.project_id == project_id,
            UserOnboardingFlag.step == step,
        )
    ).all()
    for row in rows:
        session.delete(row)
    session.commit()
    if rows:
        mixpanel.user_set_onboarding_flag(
            user=current_user,
            step=step,
            project_id=str(project_id) if project_id else None,
            done=False,
        )
    return Message(message="Success")


class TOTPStatus(BaseModel):
    enabled: bool
    # Whether this session entered a code recently enough for sensitive
    # actions, as proven by the cookie it got for doing so, and until when
    verified: bool
    verified_until: datetime | None = None


SecondFactorCookie = Annotated[
    str | None, Cookie(alias=users.SECOND_FACTOR_COOKIE)
]


def _totp_status(
    signed_in: SignedIn, second_factor_token: str | None = None
) -> TOTPStatus:
    totp = signed_in.user.totp
    enabled = totp is not None and totp.confirmed_at is not None
    try:
        expires = users.require_second_factor(
            signed_in.user, signed_in.session_id, second_factor_token
        )
    except HTTPException:
        return TOTPStatus(enabled=enabled, verified=False)
    return TOTPStatus(
        enabled=enabled,
        verified=True,
        verified_until=datetime.fromtimestamp(expires, tz=UTC),
    )


def _totp_status_with_cookie(
    signed_in: SignedIn, response: Response
) -> TOTPStatus:
    """The status after a code was entered, setting the cookie that proves
    it for this session.
    """
    token = users.create_second_factor_token(
        signed_in.user, signed_in.session_id
    )
    response.set_cookie(
        users.SECOND_FACTOR_COOKIE,
        token,
        max_age=users.SECOND_FACTOR_HOURS * 3600,
        path="/",
        secure=settings.ENVIRONMENT != "local",
        httponly=True,
        samesite="strict",
    )
    return _totp_status(signed_in, token)


@router.get("/user/totp")
def get_user_totp(
    signed_in: CurrentSession, second_factor: SecondFactorCookie = None
) -> TOTPStatus:
    """Whether two-factor authentication is set up, and whether this session
    has entered a code recently.
    """
    return _totp_status(signed_in, second_factor)


class TOTPSetup(BaseModel):
    secret: str
    otpauth_uri: str


@router.post("/user/totp")
def post_user_totp(
    session: SessionDep, signed_in: CurrentSession
) -> TOTPSetup:
    """Start setting up an authenticator app, emailing a code that
    confirming takes along with one from the app.
    """
    from urllib.parse import quote

    current_user = signed_in.user
    secret = users.start_totp_setup(
        session, current_user, signed_in.session_id
    )
    label = quote(f"Calkit:{current_user.email}")
    return TOTPSetup(
        secret=secret,
        otpauth_uri=f"otpauth://totp/{label}?secret={secret}&issuer=Calkit",
    )


class TOTPCode(BaseModel):
    code: str = Field(min_length=6, max_length=8)


class TOTPConfirm(TOTPCode):
    # The code emailed when setup started
    email_code: str = Field(min_length=6, max_length=8)


@router.post("/user/totp/confirm")
def post_user_totp_confirm(
    session: SessionDep,
    signed_in: CurrentSession,
    req: TOTPConfirm,
    response: Response,
) -> TOTPStatus:
    """Finish setting up an authenticator app with a code from it and the
    one emailed, in the session that started it.
    """
    current_user = signed_in.user
    totp = current_user.totp
    if totp is None:
        raise HTTPException(
            404, "Two-factor authentication isn't being set up"
        )
    if totp.confirmed_at is not None:
        raise HTTPException(409, "Two-factor authentication is already set up")
    if totp.setup_session_id != signed_in.session_id:
        raise HTTPException(
            409, "Two-factor setup was started in another session"
        )
    users.check_totp_setup_email_code(
        session, current_user, totp, req.email_code
    )
    users.check_totp_code(
        session, current_user, totp, req.code, signed_in.session_id
    )
    totp.confirmed_at = utcnow()
    totp.email_code_hash = None
    session.add(totp)
    session.commit()
    session.refresh(current_user)
    return _totp_status_with_cookie(signed_in, response)


@router.post("/user/totp/verify")
def post_user_totp_verify(
    session: SessionDep,
    signed_in: CurrentSession,
    req: TOTPCode,
    response: Response,
) -> TOTPStatus:
    """Enter a code, getting an HttpOnly cookie that lets this session take
    sensitive actions for a while.
    """
    current_user = signed_in.user
    totp = current_user.totp
    if totp is None or totp.confirmed_at is None:
        raise HTTPException(404, "Two-factor authentication isn't set up")
    users.check_totp_code(
        session, current_user, totp, req.code, signed_in.session_id
    )
    session.refresh(current_user)
    return _totp_status_with_cookie(signed_in, response)


@router.delete("/user/totp")
def delete_user_totp(
    session: SessionDep, signed_in: CurrentSession, req: TOTPCode
) -> TOTPStatus:
    """Turn off two-factor authentication, which takes a current code and
    signs out every other session.
    """
    current_user = signed_in.user
    totp = current_user.totp
    if totp is None or totp.confirmed_at is None:
        raise HTTPException(404, "Two-factor authentication isn't set up")
    users.check_totp_code(
        session, current_user, totp, req.code, signed_in.session_id
    )
    session.delete(totp)
    users.end_sign_in_sessions(
        session=session, user=current_user, keep=signed_in.session_id
    )
    session.commit()
    session.refresh(current_user)
    return _totp_status(signed_in)

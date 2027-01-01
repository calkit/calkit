"""Routes for orgs."""

import logging
import uuid
from datetime import datetime
from typing import Literal

import requests
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.exc import DataError
from sqlmodel import Field, Session, SQLModel, col, or_, select

import app.github
import app.stripe
from app.api.deps import CurrentUser, CurrentUserOptional, SessionDep
from app.config import settings
from app.core import (
    ACCOUNT_NAME_RULE,
    INVALID_ACCOUNT_NAMES,
    account_name_is_valid,
    utcnow,
)
from app.models import (
    ROLE_IDS,
    Account,
    DiscountCode,
    Message,
    Org,
    OrgSubscription,
    Project,
    StorageUsage,
    SubscriptionUpdate,
    UpdateSubscriptionResponse,
    User,
    UserOrgMembership,
    UserProjectAccess,
    UserSubscription,
)
from app.orgs import get_org_from_db
from app.storage import get_storage_usage
from app.subscriptions import PLAN_IDS, get_monthly_price
from app.users import get_github_token

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

router = APIRouter()


class OrgPublic(BaseModel):
    id: uuid.UUID
    name: str
    display_name: str
    github_name: str
    role: str


@router.get("/user/orgs")
def get_user_orgs(
    session: SessionDep,
    current_user: CurrentUser,
) -> list[OrgPublic]:
    resp = []
    for membership in current_user.org_memberships:
        org = membership.org
        resp.append(
            OrgPublic(
                id=org.id,
                name=org.account.name,
                display_name=org.display_name,
                github_name=org.github_name,
                role=membership.role_name,
            )
        )
    return resp


class OrgsResponse(SQLModel):
    data: list[OrgPublic]
    count: int


@router.get("/orgs")
def get_orgs(
    session: SessionDep,
    current_user: CurrentUserOptional,
    limit: int = 100,
    offset: int = 0,
    search_for: str | None = None,
) -> OrgsResponse:
    """Get a list of orgs."""
    query = (
        select(Org)
        .join(Account, Account.org_id == Org.id)  # type: ignore
        .offset(offset)
        .limit(limit)
        .order_by(Account.display_name)
    )
    if search_for is not None:
        search_for = f"%{search_for}%"
        query = query.where(Account.display_name.ilike(search_for))
    orgs = session.exec(query).all()
    count_query = (
        select(func.count())
        .select_from(Org)
        .join(
            Account,
            Account.org_id == Org.id,  # type: ignore
        )
    )
    if search_for is not None:
        count_query = count_query.where(Account.display_name.ilike(search_for))
    count = session.exec(count_query).one()
    resp = []
    for org in orgs:
        role = "none"
        if current_user is not None:
            for membership in current_user.org_memberships:
                if membership.org == org:
                    role = membership.role_name
        resp.append(
            OrgPublic(
                id=org.id,
                name=org.account.name,
                display_name=org.display_name,
                github_name=org.github_name,
                role=role,
            )
        )
    return OrgsResponse(data=resp, count=count)


class OrgPost(BaseModel):
    name: str | None = None
    display_name: str | None = None
    github_name: str


@router.post("/orgs")
def post_org(
    req: OrgPost, session: SessionDep, current_user: CurrentUser
) -> OrgPublic:
    org_name = (req.name or req.github_name).lower()
    if org_name in INVALID_ACCOUNT_NAMES:
        raise HTTPException(422, "Invalid account name")
    if not account_name_is_valid(org_name):
        raise HTTPException(422, ACCOUNT_NAME_RULE)
    # One added along with a repo by an outside collaborator has no members,
    # and can be claimed by one from GitHub
    existing = get_org_from_db(org_name=org_name, session=session)
    if existing is not None and (
        existing.user_memberships
        or existing.github_name.lower() != req.github_name.lower()
    ):
        raise HTTPException(400, "This org already exists")
    token = get_github_token(session=session, user=current_user)
    headers = {"Authorization": f"Bearer {token}"}
    org_resp = requests.get(
        f"https://api.github.com/orgs/{req.github_name}",
        headers=headers,
    )
    if org_resp.status_code != 200:
        logger.info(
            f"Could not find org {req.github_name} on "
            f"GitHub ({org_resp.status_code})"
        )
        raise HTTPException(400, "Could not fetch org from GitHub")
    # Installing the app takes a GitHub org owner, so that stands in for
    # their approval, and any member can then add the org here as its owner;
    # roles in Calkit are managed separately from those on GitHub
    install_resp = requests.get(
        f"https://api.github.com/orgs/{req.github_name}/installation",
        headers={
            "Authorization": f"Bearer {app.github.create_app_token()}",
            "Accept": "application/vnd.github+json",
        },
        timeout=15,
    )
    if install_resp.status_code == 404:
        raise HTTPException(
            400,
            "The Calkit GitHub App is not installed for this org; "
            "install it by visiting "
            "https://github.com/apps/calkit/installations/select_target",
        )
    if install_resp.status_code != 200:
        logger.warning(
            f"Could not look up the app installation for {req.github_name}: "
            f"{install_resp.status_code} ({install_resp.text[:200]})"
        )
        raise HTTPException(
            502, "Could not verify the GitHub App installation; try again"
        )
    membership_resp = requests.get(
        (
            f"https://api.github.com/orgs/{req.github_name}/"
            f"memberships/{current_user.github_username}"
        ),
        headers=headers,
    )
    if membership_resp.status_code != 200:
        logger.info(
            (
                f"User {current_user.github_username} is not a "
                f"member of org {req.github_name} on GitHub"
            )
        )
        raise HTTPException(
            membership_resp.status_code,
            "Could not verify org membership on GitHub; "
            "Ensure the app is installed by visiting "
            "https://github.com/apps/calkit/installations/select_target",
        )
    # An invitation not yet accepted is not membership
    if membership_resp.json().get("state") != "active":
        raise HTTPException(
            400,
            "Must be an active member of the GitHub org to add it; "
            "accept any pending invitation first",
        )
    if existing is not None:
        session.add(
            UserOrgMembership(
                user=current_user, org=existing, role_id=ROLE_IDS["owner"]
            )
        )
        session.commit()
        return OrgPublic(
            id=existing.id,
            name=existing.account.name,
            display_name=existing.display_name,
            github_name=existing.github_name,
            role="owner",
        )
    # Figure out the display name
    display_name = req.display_name
    if display_name is None:
        display_name = org_resp.json()["name"]
    if display_name is None:
        display_name = req.github_name
    if display_name is None:
        raise HTTPException(
            400, "Cannot detect display name; one must be provided"
        )
    org = Org(
        account=Account(
            name=org_name,
            display_name=display_name,
            github_name=req.github_name,
            github_id=org_resp.json().get("id"),
        ),
        user_memberships=[
            UserOrgMembership(user=current_user, role_id=ROLE_IDS["owner"])
        ],
        # Create new orgs with a free subscription
        subscription=OrgSubscription(
            plan_id=PLAN_IDS["free"],
            n_users=1,
            price=0.0,
            period_months=1,
            subscriber_user_id=current_user.id,
        ),
    )
    session.add(org)
    session.commit()
    session.refresh(org)
    return OrgPublic(
        id=org.id,
        name=org.account.name,
        display_name=org.display_name,
        github_name=org.github_name,
        role="owner",
    )


OrgRole = Literal["read", "write", "admin", "owner"]


def _get_org_role(org: Org, user: User) -> str | None:
    for membership in org.user_memberships:
        if membership.user_id == user.id:
            return membership.role_name
    return None


def _check_can_manage_members(org: Org, current_user: User) -> str | None:
    """Raise a 403 unless the user is a superuser or an org owner or admin.

    Returns the current user's role in the org, if any.
    """
    role = _get_org_role(org=org, user=current_user)
    if current_user.is_superuser:
        return role
    if role not in ["owner", "admin"]:
        logger.info("User is not an admin or owner of this org")
        raise HTTPException(403)
    return role


class OrgMemberPost(BaseModel):
    username: str
    role: OrgRole


@router.post("/orgs/{org_name}/members")
def add_org_member(
    org_name: str,
    req: OrgMemberPost,
    session: SessionDep,
    current_user: CurrentUser,
) -> Message:
    org = get_org_from_db(org_name=org_name, session=session)
    if org is None:
        logger.info("Org '{org_name}' does not exist")
        raise HTTPException(404)
    _check_can_manage_members(org=org, current_user=current_user)
    # TODO: Check that this user is a member of the GitHub org?
    user_query = select(User).where(
        User.account.has(name=req.username.lower())
    )
    user = session.exec(user_query).first()
    if user is None:
        logger.info("Requested user does not exist")
        raise HTTPException(404, "User does not exist")
    if user in [m.user for m in org.user_memberships]:
        raise HTTPException(400, "User already exists in org")
    # Superusers bypass seat limits so they can repair an org's membership
    # without changing its subscription
    if not current_user.is_superuser:
        # Make sure this org has enough seats left
        subscription = org.subscription
        if not org.subscription_valid:
            logger.info(f"Org {org_name} has no valid subscription")
            raise HTTPException(400, "No valid subscription")
        n_users = subscription.n_users
        taken = len(org.user_memberships)
        left = n_users - taken
        if left <= 0:
            logger.info("No seats left")
            raise HTTPException(400, "No more seats left for this org")
    membership = UserOrgMembership(
        user=user, org=org, role_id=ROLE_IDS[req.role]
    )
    session.add(membership)
    session.commit()
    return Message(message="success")


def _get_member_to_modify(
    org: Org,
    username: str,
    new_role: str | None,
    current_user: User,
    session: Session,
) -> UserOrgMembership:
    """Get a membership the current user may change to ``new_role``.

    A ``new_role`` of ``None`` means removal. Only owners and superusers may
    touch owners or grant the owner role, and nobody may remove or demote the
    org's last owner.

    Locks the org's row until the caller commits, so concurrent changes to its
    members are each checked against what the others committed.
    """
    session.exec(select(Org).where(Org.id == org.id).with_for_update()).one()
    # Memberships read before the lock may be stale
    session.expire_all()
    current_role = _check_can_manage_members(
        org=org, current_user=current_user
    )
    user_query = select(User).where(
        User.account.has(name=username.lower())  # type: ignore[attr-defined]
    )
    user = session.exec(user_query).first()
    if user is None:
        raise HTTPException(404, "User does not exist")
    membership = None
    for m in org.user_memberships:
        if m.user_id == user.id:
            membership = m
    if membership is None:
        raise HTTPException(404, "User is not a member of this org")
    touches_owner = membership.role_name == "owner" or new_role == "owner"
    if (
        touches_owner
        and current_role != "owner"
        and not current_user.is_superuser
    ):
        raise HTTPException(403, "Only org owners can manage owners")
    if membership.role_name == "owner" and new_role != "owner":
        n_owners = sum(m.role_name == "owner" for m in org.user_memberships)
        if n_owners <= 1:
            raise HTTPException(400, "Cannot remove the org's last owner")
    return membership


def _forget_github_access(
    session: Session, org: Org, user_id: uuid.UUID
) -> None:
    """Have GitHub asked again what access someone has to an org's projects,
    rather than relying on what it said before they left or were demoted.
    """
    for access in session.exec(
        select(UserProjectAccess)
        .join(Project, col(Project.id) == col(UserProjectAccess.project_id))
        .where(
            Project.owner_account_id == org.account.id,
            UserProjectAccess.user_id == user_id,
            col(UserProjectAccess.role_id).is_(None),
            # What's left of someone removed from a project keeps the link
            # they joined by from letting them back in
            or_(
                col(UserProjectAccess.github_access).is_not(None),
                col(UserProjectAccess.link_id).is_(None),
            ),
        )
    ).all():
        session.delete(access)


class OrgMemberPatch(BaseModel):
    role: OrgRole


@router.patch("/orgs/{org_name}/members/{username}")
def update_org_member(
    org_name: str,
    username: str,
    req: OrgMemberPatch,
    session: SessionDep,
    current_user: CurrentUser,
) -> Message:
    org = get_org_from_db(org_name=org_name, session=session)
    if org is None:
        logger.info(f"Org '{org_name}' does not exist")
        raise HTTPException(404)
    membership = _get_member_to_modify(
        org=org,
        username=username,
        new_role=req.role,
        current_user=current_user,
        session=session,
    )
    if ROLE_IDS[req.role] < ROLE_IDS["admin"] <= membership.role_id:
        _forget_github_access(session, org, membership.user_id)
    membership.role_id = ROLE_IDS[req.role]
    session.add(membership)
    session.commit()
    return Message(message="success")


@router.delete("/orgs/{org_name}/members/{username}")
def delete_org_member(
    org_name: str,
    username: str,
    session: SessionDep,
    current_user: CurrentUser,
) -> Message:
    org = get_org_from_db(org_name=org_name, session=session)
    if org is None:
        logger.info(f"Org '{org_name}' does not exist")
        raise HTTPException(404)
    membership = _get_member_to_modify(
        org=org,
        username=username,
        new_role=None,
        current_user=current_user,
        session=session,
    )
    _forget_github_access(session, org, membership.user_id)
    session.delete(membership)
    session.commit()
    return Message(message="success")


class OrgSubscriptionUpdate(SubscriptionUpdate):
    plan_name: Literal["standard", "professional"]
    n_users: int = Field(ge=2)


@router.put("/orgs/{org_name}/subscription")
def put_org_subscription(
    org_name: str,
    req: OrgSubscriptionUpdate,
    session: SessionDep,
    current_user: CurrentUser,
) -> UpdateSubscriptionResponse:
    # First check if this org exists, and if not, create it
    org = get_org_from_db(org_name=org_name, session=session)
    if org is None:
        logger.info("Org '{org_name}' does not exist")
        post_org(
            OrgPost(github_name=org_name),
            session=session,
            current_user=current_user,
        )
        org = get_org_from_db(org_name=org_name, session=session)
    else:
        if org.subscription is not None:
            raise HTTPException(400, "Org already has a subscription")
        # Ensure this user is an owner
        membership = None
        for m in org.user_memberships:  # type: ignore
            if m.user == current_user:
                membership = m
                break
        if membership is None:
            raise HTTPException(400, "Must be an org owner")
    if org is None:
        raise HTTPException(404, "Org not found")
    # Make sure there are enough seats for this org's current members
    if len(org.user_memberships) > req.n_users:  # type: ignore
        raise HTTPException(400, "Not enough seats for current org size")
    plan_id = PLAN_IDS[req.plan_name]
    discount_code = None
    period_months = 1 if req.period == "monthly" else 12
    if req.discount_code is not None:
        try:
            discount_code = session.get(DiscountCode, req.discount_code)
            if discount_code.redeemed is not None:  # type: ignore
                raise HTTPException(
                    400, "Discount code has already been redeemed"
                )
        except DataError:
            logger.info("User provided invalid discount code")
    if discount_code is not None:
        if discount_code.n_users != req.n_users:
            raise HTTPException(
                400, "Discount code number of users does not match"
            )
        price = discount_code.price
        years = discount_code.months // 12
        months = discount_code.months % 12
        today = utcnow().date()
        paid_until = datetime(
            today.year + years, today.month + months, today.day
        )
        discount_code.redeemed = utcnow()
        discount_code.redeemed_by_user_id = current_user.id
    else:
        price = get_monthly_price(req.plan_name, period=req.period)
        paid_until = None
    org.subscription = OrgSubscription(
        org_id=org.id,
        price=price,
        paid_until=paid_until,
        period_months=period_months,
        plan_id=plan_id,
        n_users=req.n_users,
        subscriber_user_id=current_user.id,
    )
    # Handle any discount codes
    if price > 0.0:
        # We need to setup payment stuff in Stripe
        customer = app.stripe.get_or_create_user_customer(current_user)
        # TODO: If this is an update, we need to handle that
        # Get the Stripe price object for this plan
        stripe_price = app.stripe.get_price(plan_id=plan_id, period=req.period)
        stripe_session = app.stripe.stripe.checkout.Session.create(
            client_reference_id=current_user.id,  # type: ignore
            customer=customer.id,
            mode="subscription",
            line_items=[dict(price=stripe_price.id, quantity=req.n_users)],  # type: ignore
            ui_mode="embedded",
            return_url=settings.frontend_host,
            subscription_data={
                "description": f"{req.n_users} users for {org_name}.",
                "metadata": {"org_id": org.id, "plan_id": plan_id},
            },  # type: ignore
        )
        session_secret = stripe_session.client_secret
        org.subscription.processor_price_id = stripe_price.id  # type: ignore
        org.subscription.processor = "stripe"
    # If the current user doesn't have a subscription, give them a free one
    if current_user.subscription is None:
        current_user.subscription = UserSubscription(
            user_id=current_user.id,
            plan_id=0,
            price=0.0,
            period_months=1,
        )
    session.commit()
    session.refresh(org.subscription)
    return UpdateSubscriptionResponse(
        subscription=org.subscription,
        stripe_session_client_secret=session_secret,
    )


@router.get("/orgs/{org_name}/storage")
def get_org_storage(
    org_name: str,
    session: SessionDep,
    current_user: CurrentUser,
) -> StorageUsage:
    org = get_org_from_db(org_name=org_name, session=session)
    if org is None:
        logger.info(f"Org '{org_name}' does not exist")
        raise HTTPException(404)
    # Ensure the current user is an org admin or owner
    role = None
    for membership in current_user.org_memberships:
        if membership.org.account.name == org_name:
            role = membership.role_name
    if role not in ["owner", "admin"]:
        logger.info("User is not an admin or owner of this org")
        raise HTTPException(403)
    limit = org.subscription.storage_limit
    used = get_storage_usage(org.account.name)
    return StorageUsage(used_gb=used, limit_gb=limit)


class OrgUserPublic(BaseModel):
    name: str
    github_name: str | None
    role: str


@router.get("/orgs/{org_name}/users")
def get_org_users(
    org_name: str,
    session: SessionDep,
    current_user: CurrentUser,
) -> list[OrgUserPublic]:
    org = get_org_from_db(org_name=org_name, session=session)
    if org is None:
        logger.info(f"Org '{org_name}' does not exist")
        raise HTTPException(404)
    role = _get_org_role(org=org, user=current_user)
    if role is None and not current_user.is_superuser:
        logger.info("User is not a member of this org")
        raise HTTPException(403)
    resp = []
    for membership in org.user_memberships:
        user = membership.user
        resp.append(
            OrgUserPublic(
                name=user.account.name,
                github_name=user.github_username,
                role=membership.role_name,
            )
        )
    return resp

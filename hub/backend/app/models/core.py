"""Core models that should make it into the top-level ``models`` namespace."""

import posixpath
import uuid
from datetime import date, datetime
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    ClassVar,
    Literal,
    Union,
    get_args,
)
from urllib.parse import urlparse

import sqlalchemy

from app import title_from_path, utcnow
from calkit.models.core import PresentationKind as CkPresentationKind
from calkit.models.core import PublicationKind as CkPublicationKind

if TYPE_CHECKING:
    # Release lives in app.models.releases (imported into the app.models
    # namespace via __init__); this guarded import resolves the "Release"
    # forward reference in Project.releases for type checkers without creating
    # a runtime circular import.
    from app.models.releases import Release
from pydantic import (
    AfterValidator,
    BaseModel,
    EmailStr,
    computed_field,
    field_validator,
    model_validator,
)
from sqlmodel import Field, Relationship, SQLModel

from app.subscriptions import (
    PLAN_IDS,
    PLAN_NAMES,
    get_private_projects_limit,
    get_storage_limit,
)


class Account(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    name: str = Field(min_length=2, max_length=64, unique=True)
    display_name: str | None = Field(default=None, max_length=64)
    created: datetime = Field(
        default_factory=utcnow,
        sa_column_kwargs=dict(
            server_default=sqlalchemy.func.current_timestamp()
        ),
    )
    user_id: uuid.UUID | None = Field(
        default=None, foreign_key="user.id", nullable=True
    )
    org_id: uuid.UUID | None = Field(
        default=None, foreign_key="org.id", nullable=True
    )
    # Null for accounts created without GitHub (email/Google signup). Project
    # owners must still have a github_name until git hosting is decoupled from
    # GitHub; collaborators need not.
    github_name: str | None = Field(default=None)
    # Of a user's GitHub account, which keeps it when it's renamed; null until
    # it's known
    github_id: int | None = Field(
        default=None, sa_type=sqlalchemy.BigInteger, index=True
    )
    # Relationships
    owned_projects: list["Project"] = Relationship(
        back_populates="owner_account",
        cascade_delete=True,
    )
    user: Union["User", None] = Relationship(back_populates="account")
    org: Union["Org", None] = Relationship(back_populates="account")

    @computed_field
    @property
    def type(self) -> str:
        if self.user_id is not None:
            return "user"
        elif self.org_id is not None:
            return "org"
        else:
            raise ValueError("Account is neither a user nor org account")


# Shared properties
class UserBase(SQLModel):
    email: EmailStr = Field(unique=True, index=True, max_length=255)
    is_active: bool = True
    is_superuser: bool = False
    full_name: str | None = Field(default=None, max_length=255)


# Properties to receive via API on creation
class UserCreate(UserBase):
    password: str = Field(min_length=8, max_length=40)
    account_name: str | None = Field(default=None, max_length=64)
    github_username: str | None = Field(default=None, max_length=64)


class UserRegister(SQLModel):
    email: EmailStr = Field(max_length=255)
    password: str = Field(min_length=8, max_length=40)
    account_name: str | None = Field(default=None, max_length=64)
    full_name: str | None = Field(default=None, max_length=255)
    analytics_consent: bool | None = None


# Properties to receive via API on update, all are optional
class UserUpdate(UserBase):
    email: EmailStr | None = Field(default=None, max_length=255)  # type: ignore
    password: str | None = Field(default=None, min_length=8, max_length=40)


class UserUpdateMe(SQLModel):
    full_name: str | None = Field(default=None, max_length=255)
    email: EmailStr | None = Field(default=None, max_length=255)
    github_username: str | None = Field(default=None, max_length=255)
    analytics_consent: bool | None = None
    # The code emailed to the current address, which changing a verified
    # one takes
    email_code: str | None = Field(default=None, max_length=8)


class UpdatePassword(SQLModel):
    current_password: str = Field(min_length=8, max_length=40)
    new_password: str = Field(min_length=8, max_length=40)


class UserGitHubToken(SQLModel, table=True):
    user_id: uuid.UUID = Field(foreign_key="user.id", primary_key=True)
    updated: datetime = Field(
        default_factory=utcnow,
        sa_column_kwargs=dict(
            server_onupdate=sqlalchemy.func.now(),
            server_default=sqlalchemy.func.now(),
        ),
    )
    access_token: str  # These should be encrypted
    refresh_token: str
    expires: datetime | None
    refresh_token_expires: datetime | None


class UserZenodoToken(SQLModel, table=True):
    user_id: uuid.UUID = Field(foreign_key="user.id", primary_key=True)
    updated: datetime = Field(
        default_factory=utcnow,
        sa_column_kwargs=dict(
            server_onupdate=sqlalchemy.func.now(),
            server_default=sqlalchemy.func.now(),
        ),
    )
    access_token: str  # These should be encrypted
    refresh_token: str
    expires: datetime | None
    refresh_token_expires: datetime | None


class UserOverleafToken(SQLModel, table=True):
    user_id: uuid.UUID = Field(foreign_key="user.id", primary_key=True)
    updated: datetime = Field(
        default_factory=utcnow,
        sa_column_kwargs=dict(
            server_onupdate=sqlalchemy.func.now(),
            server_default=sqlalchemy.func.now(),
        ),
    )
    access_token: str  # These should be encrypted
    expires: datetime | None = Field(default=None)


class UserExternalCredential(SQLModel, table=True):
    __table_args__ = (
        sqlalchemy.UniqueConstraint(
            "user_id",
            "provider",
            "label",
            name="uq_userexternalcredential_user_provider_label",
        ),
        sqlalchemy.Index(
            "ix_userexternalcredential_user_provider",
            "user_id",
            "provider",
        ),
    )
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="user.id")
    provider: str = Field(min_length=2, max_length=64)
    credential_type: str = Field(default="oauth2", min_length=2, max_length=64)
    label: str = Field(default="default", min_length=1, max_length=128)
    secret_payload: str  # This should be encrypted
    scopes: str | None = Field(default=None, max_length=2048)
    provider_account_id: str | None = Field(default=None, max_length=255)
    metadata_json: dict[str, Any] | None = Field(
        default=None,
        sa_column=sqlalchemy.Column(sqlalchemy.JSON, nullable=True),
    )
    updated: datetime = Field(
        default_factory=utcnow,
        sa_column_kwargs=dict(
            server_onupdate=sqlalchemy.func.now(),
            server_default=sqlalchemy.func.now(),
        ),
    )
    expires: datetime | None = Field(default=None)
    refresh_token_expires: datetime | None = Field(default=None)
    # Relationships
    user: "User" = Relationship(back_populates="external_credentials")


# Whether everyone can link machines, for workspaces, rather than only
# superusers
MACHINES_FOR_EVERYONE = True


# Database model, database table inferred from class name
class User(UserBase, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    hashed_password: str
    stripe_customer_id: str | None = None
    zenodo_user_id: str | None = None
    # When the user proved the address is theirs, by entering an emailed
    # code or following its link; null until then. A Google or GitHub
    # sign-in that vouched for the address sets it too.
    email_verified_at: datetime | None = Field(default=None)
    # Whether the user allows usage analytics; null until they answer. Saved
    # on the account so server-side events can respect it too.
    analytics_consent: bool | None = Field(default=None)
    # Relationships
    account: Account = Relationship(back_populates="user", cascade_delete=True)
    github_token: UserGitHubToken | None = Relationship(cascade_delete=True)
    zenodo_token: UserZenodoToken | None = Relationship(cascade_delete=True)
    overleaf_token: UserOverleafToken | None = Relationship(
        cascade_delete=True
    )
    refresh_tokens: list["RefreshToken"] = Relationship(
        back_populates="user",
        cascade_delete=True,
    )
    machines: list["Machine"] = Relationship(
        back_populates="user",
        cascade_delete=True,
    )
    totp: Union["UserTOTP", None] = Relationship(cascade_delete=True)
    external_credentials: list[UserExternalCredential] = Relationship(
        back_populates="user",
        cascade_delete=True,
    )
    org_memberships: list["UserOrgMembership"] = Relationship(
        back_populates="user",
        cascade_delete=True,
    )
    subscription: Union["UserSubscription", None] = Relationship(
        back_populates="user", cascade_delete=True
    )
    project_access: list["UserProjectAccess"] = Relationship(
        back_populates="user",
        cascade_delete=True,
        # Disambiguate from the invited_by_user_id FK on UserProjectAccess.
        sa_relationship_kwargs={"foreign_keys": "[UserProjectAccess.user_id]"},
    )
    project_comments: list["ProjectComment"] = Relationship(
        back_populates="user",
        cascade_delete=True,
    )
    notifications: list["Notification"] = Relationship(
        back_populates="user",
        cascade_delete=True,
    )
    onboarding_flags: list["UserOnboardingFlag"] = Relationship(
        back_populates="user",
        cascade_delete=True,
    )
    feedback: list["Feedback"] = Relationship(
        back_populates="user",
        cascade_delete=True,
    )
    email_verification: Union["UserEmailVerification", None] = Relationship(
        back_populates="user", cascade_delete=True
    )
    dvc_pushes: list["ProjectDvcPush"] = Relationship(
        back_populates="user", cascade_delete=True
    )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def email_verified(self) -> bool:
        """Whether the account's email is known to belong to whoever holds it.

        Signing up with a password never checks the address, so anyone can
        register someone else's email and wait; the verification flow,
        which stamps ``email_verified_at``, is what settles it. Signing in
        through Google also checks it (Google only reports an address it
        has verified, and login refuses the rest) and records which
        address that was on the credential it leaves behind. Only a match
        with the account's own email counts there: a Google account
        connected from settings can be any Google account.
        """
        if self.email_verified_at is not None:
            return True
        cred = self.get_external_credential("google")
        return (
            cred is not None
            and cred.provider_account_id is not None
            and cred.provider_account_id.lower() == self.email.lower()
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def can_link_machines(self) -> bool:
        """Whether the user can link machines, for workspaces."""
        return self.is_superuser or MACHINES_FOR_EVERYONE

    @computed_field
    @property
    def created(self) -> datetime:
        """When this user signed up.

        Read off the account rather than stored again here: the two are
        created in the same transaction, so a column on the user would be a
        second copy of the same fact, free to drift from it.
        """
        return self.account.created

    @computed_field
    @property
    def github_username(self) -> str | None:
        return self.account.github_name

    @property
    def owned_projects(self) -> list["Project"]:
        return self.account.owned_projects

    def get_external_credential(
        self, provider: str, label: str = "default"
    ) -> UserExternalCredential | None:
        for cred in self.external_credentials:
            if cred.provider == provider and cred.label == label:
                return cred
        return None


# Properties to return via API, id is always required
class UserPublic(UserBase):
    id: uuid.UUID
    created: datetime
    github_username: str | None
    email_verified: bool
    can_link_machines: bool
    subscription: Union["UserSubscription", None]
    analytics_consent: bool | None = None


class UserEmailVerification(SQLModel, table=True):
    """A code emailed to a user to prove the address is theirs.

    One row per user, replaced on each send: only the hash of the code is
    kept, and it stops working when it expires, after too many wrong
    guesses (six digits is a small space to search), or once it's used,
    when the row is deleted.
    """

    user_id: uuid.UUID = Field(foreign_key="user.id", primary_key=True)
    code_hash: str = Field(max_length=64)
    created: datetime = Field(default_factory=utcnow)
    expires: datetime
    attempts: int = Field(default=0)
    # Relationships
    user: User = Relationship(back_populates="email_verification")


class UserDailyCount(SQLModel, table=True):
    """How many times today a user did something limited per day, e.g.,
    entered a wrong emailed code.
    """

    user_id: uuid.UUID = Field(
        foreign_key="user.id", primary_key=True, ondelete="CASCADE"
    )
    kind: str = Field(primary_key=True, max_length=32)
    day: date
    count: int = 0


class UserAdminPublic(UserPublic):
    """A user as listed for a superuser, with what they own."""

    n_projects: int = 0
    n_private_projects: int = 0


class UsersPublic(SQLModel):
    data: list[UserAdminPublic]
    count: int


class Org(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    # Relationships
    account: Account = Relationship(back_populates="org")
    user_memberships: list["UserOrgMembership"] = Relationship(
        back_populates="org"
    )
    subscription: "OrgSubscription" = Relationship(back_populates="org")

    @computed_field
    @property
    def display_name(self) -> str:
        return self.account.display_name or self.account.name

    @computed_field
    @property
    def github_name(self) -> str:
        # Orgs are always created with a GitHub name.
        if self.account.github_name is None:
            raise ValueError("Org account has no github_name")
        return self.account.github_name

    @property
    def owned_projects(self) -> list["Project"]:
        return self.account.owned_projects

    @property
    def subscription_valid(self) -> bool:
        """Check if the org has a valid subscription."""
        if self.subscription is None:
            return False
        if self.subscription.paid_until is None:
            return True
        return self.subscription.paid_until >= utcnow()


# These could be put in the database, but that seems unnecessary
ROLE_IDS = {
    name: n for n, name in enumerate(["read", "write", "admin", "owner"])
}
ROLE_NAMES = {i: name for name, i in ROLE_IDS.items()}


# Track user membership in an org
class UserOrgMembership(SQLModel, table=True):
    user_id: uuid.UUID = Field(foreign_key="user.id", primary_key=True)
    org_id: uuid.UUID = Field(foreign_key="org.id", primary_key=True)
    role_id: int = Field(ge=min(ROLE_IDS.values()), le=max(ROLE_IDS.values()))
    # Relationships
    user: User = Relationship(back_populates="org_memberships")
    org: Org = Relationship(back_populates="user_memberships")

    @computed_field
    @property
    def role_name(self) -> str:
        return ROLE_NAMES[self.role_id]


class _SubscriptionBase(SQLModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    created: datetime = Field(default_factory=utcnow)
    period_months: int
    price: float
    paid_until: datetime | None = None
    plan_id: int = Field(
        ge=min(PLAN_IDS.values()),
        le=max(PLAN_IDS.values()),
    )
    is_active: bool = True
    processor: str | None = None
    processor_product_id: str | None = None
    processor_price_id: str | None = None
    processor_subscription_id: str | None = None

    @computed_field
    @property
    def plan_name(self) -> str:
        return PLAN_NAMES[self.plan_id]

    @property
    def storage_limit(self) -> int:
        """Return the storage limit in GB."""
        return get_storage_limit(self.plan_name)  # type: ignore

    @property
    def private_projects_limit(self) -> int | None:
        """Return the max number of private projects for a subscription."""
        return get_private_projects_limit(self.plan_name)  # type: ignore


class OrgSubscription(_SubscriptionBase, table=True):
    org_id: uuid.UUID = Field(foreign_key="org.id", primary_key=True)
    n_users: int = Field(ge=1)
    subscriber_user_id: uuid.UUID = Field(foreign_key="user.id")
    # Relationships
    org: Org = Relationship(back_populates="subscription")


class UserSubscription(_SubscriptionBase, table=True):
    user_id: uuid.UUID = Field(foreign_key="user.id", primary_key=True)
    # Relationships
    user: User = Relationship(back_populates="subscription")


class SubscriptionUpdate(BaseModel):
    plan_name: Literal["free", "standard", "professional"]
    period: Literal["monthly", "annual"]
    discount_code: str | None = None


class UserSubscriptionAdminUpdate(BaseModel):
    """A superuser's direct edit of a user's subscription, bypassing Stripe."""

    plan_name: Literal["free", "standard", "professional"]
    period_months: Literal[1, 12]
    price: float = Field(ge=0)
    paid_until: datetime | None = None

    @model_validator(mode="after")
    def check_consistent(self) -> "UserSubscriptionAdminUpdate":
        if self.plan_name == "free" and self.price != 0:
            raise ValueError("The free plan can't have a price")
        # Without it, a paid plan is checked against Stripe and dropped; a
        # $0 comp without one runs indefinitely
        if self.price > 0 and self.paid_until is None:
            raise ValueError("paid_until is required for a paid plan")
        return self


class UpdateSubscriptionResponse(BaseModel):
    subscription: UserSubscription | OrgSubscription
    stripe_session_client_secret: str | None


class DiscountCode(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    created: datetime = Field(default_factory=utcnow)
    created_by_user_id: uuid.UUID = Field(foreign_key="user.id")
    created_for_account_id: uuid.UUID | None = Field(
        foreign_key="account.id",
        nullable=True,
        default=None,
    )
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    plan_id: int = Field(
        ge=min(PLAN_IDS.values()),
        le=max(PLAN_IDS.values()),
    )
    price: float
    months: int
    n_users: int = 1
    redeemed: datetime | None = None
    redeemed_by_user_id: uuid.UUID | None = Field(
        foreign_key="user.id",
        nullable=True,
        default=None,
    )

    @property
    def plan_name(self) -> str:
        return PLAN_NAMES[self.plan_id]


class DiscountCodePost(BaseModel):
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    created_for_account_name: str | None = None
    n_users: int = 1
    plan_name: Literal["standard", "professional"]
    price: float
    months: int


# Generic message
class Message(SQLModel):
    message: str


# JSON payload containing access token
class Token(SQLModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int | None = None
    refresh_token: str | None = None


# Contents of JWT token
class TokenPayload(SQLModel):
    sub: str | None = None


class UserTokenPublic(SQLModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="user.id")
    scope: str | None = None
    created: datetime = Field(default_factory=utcnow)
    updated: datetime = Field(default_factory=utcnow)
    expires: datetime
    is_active: bool
    description: str | None = Field(default=None, max_length=256)
    last_used: datetime | None = Field(default=None)
    # The machine it was made for, as its CLI token, which
    # revoking the machine deactivates
    machine_id: uuid.UUID | None = Field(
        default=None, foreign_key="machine.id", ondelete="CASCADE"
    )


class UserToken(UserTokenPublic, table=True):
    selector: str | None = Field(
        default=None, index=True, unique=True, max_length=32
    )
    hashed_verifier: str | None = Field(default=None, max_length=64)
    # Relationships
    user: User = Relationship()

    @property
    def expired(self) -> bool:
        """Check if the token has expired."""
        if self.expires is None:
            return False
        return self.expires < utcnow()


class UserTOTP(SQLModel, table=True):
    """An authenticator app generating time-based one-time passwords
    (TOTP), used as a second factor before sensitive actions, e.g.,
    opening sessions on a machine.
    """

    user_id: uuid.UUID = Field(
        foreign_key="user.id", primary_key=True, ondelete="CASCADE"
    )
    # Encrypted with the app's Fernet keys
    secret: str = Field(max_length=512)
    # The sign-in that started setting it up, which only it can finish
    setup_session_id: uuid.UUID | None = Field(default=None)
    created: datetime = Field(default_factory=utcnow)
    # Null until the user proves the app works by entering a code from it
    confirmed_at: datetime | None = Field(default=None)
    last_verified_at: datetime | None = Field(default=None)
    # So a code can't be used twice
    last_used_step: int | None = Field(
        default=None, sa_type=sqlalchemy.BigInteger
    )
    # A code emailed when setting it up, so a leaked token alone can't add an
    # attacker's app; stored as an HMAC like email verification codes
    email_code_hash: str | None = Field(default=None, max_length=64)
    email_code_expires: datetime | None = Field(default=None)
    email_code_attempts: int = 0


class MachinePublic(SQLModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(
        foreign_key="user.id", index=True, ondelete="CASCADE"
    )
    name: str = Field(min_length=1, max_length=64)
    hostname: str | None = Field(default=None, max_length=255)
    system_machine_id: str | None = Field(default=None, max_length=255)
    platform: str | None = Field(default=None, max_length=64)
    calkit_version: str | None = Field(default=None, max_length=64)
    # Hosts this machine serves, so stages whose environment names one can
    # run through it
    hosts: list[str] = Field(
        default_factory=list,
        sa_column=sqlalchemy.Column(
            sqlalchemy.JSON, nullable=False, server_default="[]"
        ),
    )
    created: datetime = Field(default_factory=utcnow)
    last_seen: datetime | None = Field(default=None)
    # How it runs: "service", "foreground", or "cron", which only connects
    # when asked
    mode: str | None = Field(default=None, max_length=16)
    # Whether it was connected to the relay at its latest check-in, which a
    # machine in cron mode that's only asking whether to connect isn't
    connected: bool = False
    # When the owner last asked it to connect, for machines in cron mode
    connect_requested_at: datetime | None = Field(default=None)
    # Whether it will restart once idle, e.g., after Calkit was upgraded
    restart_pending: bool = False
    # Whether its owner asked it to restart and it hasn't heard yet
    restart_requested: bool = False
    is_active: bool = True


class Machine(MachinePublic, table=True):
    # Names are unique among the user's active machines, so a revoked
    # one's name can be used again
    __table_args__ = (
        sqlalchemy.Index(
            "uq_machine_user_name_active",
            "user_id",
            "name",
            unique=True,
            postgresql_where=sqlalchemy.text("is_active"),
        ),
    )
    selector: str = Field(index=True, unique=True, max_length=32)
    hashed_verifier: str = Field(max_length=64)
    # Its own P-256 public key as a JWK, which browsers check its replies
    # with; set once, from registration or its first check-in
    public_key: dict[str, str] | None = Field(
        default=None, sa_column=sqlalchemy.Column(sqlalchemy.JSON)
    )
    # When its owner asked for a CLI token to be issued to it
    cli_token_requested_at: datetime | None = Field(default=None)
    # When a browser last connected to it, for counting who uses machines
    last_used: datetime | None = Field(default=None)
    # Relationships
    user: User = Relationship(back_populates="machines")
    workspaces: list["MachineWorkspace"] = Relationship(
        back_populates="machine", cascade_delete=True
    )


class MachineWorkspace(SQLModel, table=True):
    """A project checkout on a machine, as of its latest check-in."""

    __table_args__ = (
        sqlalchemy.UniqueConstraint(
            "machine_id", "path", name="uq_machineworkspace_machine_path"
        ),
        sqlalchemy.Index(
            "ix_machineworkspace_project", "owner_name", "project_name"
        ),
    )
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    machine_id: uuid.UUID = Field(
        foreign_key="machine.id", index=True, ondelete="CASCADE"
    )
    path: str = Field(max_length=4096)
    # "personal" checkouts, or "managed" ones Calkit uses to run stages
    kind: str = Field(max_length=16)
    # The project, lowercased for matching, if the machine could tell
    owner_name: str | None = Field(default=None, max_length=255)
    project_name: str | None = Field(default=None, max_length=255)
    branch: str | None = Field(default=None, max_length=256)
    commit: str | None = Field(default=None, max_length=64)
    dirty: bool | None = None
    ahead: int | None = None
    behind: int | None = None
    # Whether a pipeline run held DVC's lock at the check-in
    running: bool = False
    # Which stages were running and since when, and how the latest run
    # ended, as the machine reported them
    run_state: dict = Field(
        default_factory=dict,
        sa_column=sqlalchemy.Column(
            sqlalchemy.JSON, nullable=False, server_default="{}"
        ),
    )
    updated: datetime = Field(default_factory=utcnow)
    # Relationships
    machine: Machine = Relationship(back_populates="workspaces")


class DeviceAuth(SQLModel, table=True):
    """A pending CLI device auth request."""

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    device_code: str = Field(index=True, unique=True, max_length=64)
    created: datetime = Field(
        default_factory=utcnow,
        sa_column_kwargs=dict(
            server_default=sqlalchemy.func.current_timestamp()
        ),
    )
    expires: datetime
    hostname: str | None = Field(default=None, max_length=255)
    user_id: uuid.UUID | None = Field(
        default=None, foreign_key="user.id", nullable=True
    )

    @property
    def expired(self) -> bool:
        if self.expires is None:
            return False
        return self.expires < utcnow()


class RefreshToken(SQLModel, table=True):
    """A long-lived refresh token used to obtain new access tokens.

    The raw token value is never stored. Only sha256(token) is persisted so
    that a database dump cannot be used to impersonate users.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="user.id")
    token_hash: str = Field(index=True, unique=True, max_length=64)
    created: datetime = Field(
        default_factory=utcnow,
        sa_column_kwargs=dict(
            server_default=sqlalchemy.func.current_timestamp()
        ),
    )
    expires: datetime
    is_active: bool = True
    description: str | None = Field(default=None, max_length=256)
    # Shared by every token rotated from the same sign-in, so it names that
    # sign-in for as long as it lasts
    session_id: uuid.UUID | None = Field(default=None, index=True)
    # Whether a person signed in through the web app, rather than a script
    # or the CLI, which some actions, e.g., opening a shell, require
    interactive: bool = Field(
        default=False, sa_column_kwargs=dict(server_default=sqlalchemy.false())
    )
    # When it was exchanged for a new one, after which it only works for a
    # short grace period, and using it later ends its session
    rotated_at: datetime | None = Field(default=None)
    # Relationships
    user: "User" = Relationship(back_populates="refresh_tokens")

    @property
    def expired(self) -> bool:
        return self.expires < utcnow()


class RefreshTokenRequest(SQLModel):
    refresh_token: str


class NewPassword(SQLModel):
    token: str
    new_password: str = Field(min_length=8, max_length=40)


class ProjectBase(SQLModel):
    name: str = Field(min_length=3, max_length=255)
    title: str = Field(min_length=3, max_length=255)
    description: str | None = Field(
        default=None, min_length=0, max_length=2048
    )
    is_public: bool = Field(default=False)
    created: datetime | None = Field(default_factory=utcnow)
    updated: datetime | None = Field(default_factory=utcnow)
    git_repo_url: str = Field(max_length=2048)
    # The folder in the repo holding the project's calkit.yaml, as a POSIX
    # path, or None for the repo root
    path: str | None = Field(default=None, max_length=512)
    latest_git_rev: str | None = Field(
        max_length=40, nullable=True, default=None
    )
    status: str | None = Field(default=None, min_length=4, max_length=32)
    status_updated: datetime | None = Field(default_factory=utcnow)
    status_message: str | None = Field(default=None, max_length=2048)


# Joins the names along a subproject's chain in its address, e.g.,
# 'paper~figs', which the API takes wherever it takes a project's name. Not
# allowed in a name, so an address can't be read two ways. Never stored.
SUBPROJECT_SEP = "~"


class Project(ProjectBase, table=True):
    # A top-level project has a name unique to its owner, and a subproject a
    # name unique within its superproject, so a lookup by owner and name
    # can't match a subproject (see docs/dev/hub/subprojects.md)
    __table_args__ = (
        sqlalchemy.CheckConstraint(
            "(superproject_id IS NULL AND name IS NOT NULL"
            " AND subproject_name IS NULL)"
            " OR (superproject_id IS NOT NULL AND name IS NULL"
            " AND subproject_name IS NOT NULL)",
            name="ck_project_name_or_subproject_name",
        ),
        sqlalchemy.Index(
            "uq_project_owner_name",
            "owner_account_id",
            sqlalchemy.text("lower(name)"),
            unique=True,
        ),
        sqlalchemy.Index(
            "uq_project_subproject_name",
            "superproject_id",
            sqlalchemy.text("lower(subproject_name)"),
            unique=True,
        ),
        # One project per folder of a repo, except submodules nested under
        # projects, of which each superproject has its own
        sqlalchemy.Index(
            "uq_project_repo_path",
            sqlalchemy.text(
                r"regexp_replace(lower(git_repo_url), '\.git$', '')"
            ),
            sqlalchemy.text("coalesce(path, '')"),
            unique=True,
            postgresql_where=sqlalchemy.text(
                "superproject_id IS NULL OR path IS NOT NULL"
            ),
        ),
    )
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    # Which the repo keeps when it's renamed; null until it's known
    github_repo_id: int | None = Field(
        default=None, sa_type=sqlalchemy.BigInteger
    )
    # None for a subproject, which has a subproject_name instead
    name: str | None = Field(  # type: ignore[assignment]
        default=None, min_length=3, max_length=255
    )
    subproject_name: str | None = Field(
        default=None, min_length=3, max_length=255
    )
    owner_account_id: uuid.UUID = Field(foreign_key="account.id")
    # Whether anyone who can read it and signs in with GitHub can comment on
    # it or suggest changes in their fork without being asked, which GitHub
    # lets them do with a pull request anyway
    public_collab: Literal["off", "comment", "suggest"] = Field(
        default="suggest",
        sa_type=sqlalchemy.String(16),
        sa_column_kwargs={"server_default": "suggest"},
    )
    # When this project's Overleaf links were last read out of its
    # calkit.yaml. Set even when nothing was found, so a project without
    # any links isn't re-read on every lookup.
    overleaf_scanned: datetime | None = Field(default=None)
    # The project this one was made from, e.g., a template, which it doesn't
    # stay part of
    derived_from_project_id: uuid.UUID | None = Field(
        foreign_key="project.id", default=None, ondelete="SET NULL"
    )
    # The project whose calkit.yaml lists this one under 'subprojects', as a
    # folder of its repo, or as a Git submodule whose repo isn't a project
    # of its own, with that repo's URL and no path. Set from that file,
    # never from this project's path: a project in a subfolder of the same
    # repo can just as well be an unrelated neighbor.
    superproject_id: uuid.UUID | None = Field(
        foreign_key="project.id", default=None, ondelete="CASCADE"
    )
    # Where DVC objects go; null means the hub's own object storage
    dvc_storage_id: uuid.UUID | None = Field(
        foreign_key="storageresource.id", default=None, ondelete="SET NULL"
    )
    # Relationships
    owner_account: Account = Relationship(back_populates="owned_projects")
    superproject: Union["Project", None] = Relationship(
        sa_relationship_kwargs={
            "remote_side": "Project.id",
            "foreign_keys": "[Project.superproject_id]",
        }
    )
    # Storage dedicated to a project points back at it, so the key is named
    dvc_storage: Union["StorageResource", None] = Relationship(
        sa_relationship_kwargs={"foreign_keys": "[Project.dvc_storage_id]"}
    )
    storage_history: list["ProjectStorageHistory"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    former_locations: list["ProjectFormerLocation"] = Relationship(
        cascade_delete=True,
        sa_relationship_kwargs={
            "foreign_keys": "[ProjectFormerLocation.project_id]"
        },
    )
    user_access_records: list["UserProjectAccess"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    questions: list["Question"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    datasets: list["Dataset"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    file_locks: list["FileLock"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    overleaf_links: list["OverleafLink"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    google_files: list["ProjectGoogleFile"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    access_links: list["ProjectAccessLink"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    part_access: list["ProjectPartAccess"] = Relationship(cascade_delete=True)
    todos: list["Todo"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    project_comments: list["ProjectComment"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    notifications: list["Notification"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    releases: list["Release"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    onboarding_flags: list["UserOnboardingFlag"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    dvc_pushes: list["ProjectDvcPush"] = Relationship(
        back_populates="project", cascade_delete=True
    )
    pipeline_runs: list["ProjectPipelineRun"] = Relationship(
        back_populates="project", cascade_delete=True
    )

    @computed_field
    @property
    def owner_account_name(self) -> str:
        return self.owner_account.name

    @property
    def address(self) -> str:
        """The name the API takes for this project, its own for a top-level
        one and its chain's joined, e.g., 'paper~figs', for a subproject.
        """
        if self.superproject_id is None:
            assert self.name is not None
            return self.name
        assert self.superproject is not None
        assert self.subproject_name is not None
        return (
            self.superproject.address + SUBPROJECT_SEP + self.subproject_name
        )

    @property
    def root(self) -> "Project":
        """The top-level project this one is nested in, or itself."""
        project = self
        while project.superproject is not None:
            project = project.superproject
        return project

    @computed_field
    @property
    def owner_account_display_name(self) -> str:
        return self.owner_account.display_name or self.owner_account.name

    @computed_field
    @property
    def owner_account_type(self) -> str:
        return self.owner_account.type

    @computed_field
    @property
    def owner_github_name(self) -> str:
        # Project owners must have a GitHub account (collaborators need not)
        # until git hosting is decoupled from GitHub.
        if self.owner_account.github_name is None:
            raise ValueError("Project owner account has no github_name")
        return self.owner_account.github_name

    @property
    def owner(self) -> User | Org | None:
        if self.owner_account_type == "user":
            return self.owner_account.user
        elif self.owner_account_type == "org":
            return self.owner_account.org

    @property
    def current_user_access(
        self,
    ) -> Literal["read", "write", "admin", "owner"] | None:
        return getattr(self, "_current_user_access", None)

    @current_user_access.setter
    def current_user_access(
        self, val: Literal["read", "write", "admin", "owner"] | None
    ):
        self._current_user_access = val

    @property
    def current_user_can_write(self) -> bool:
        return self.current_user_access in ("write", "admin", "owner")

    @property
    def current_user_is_admin(self) -> bool:
        return self.current_user_access in ("admin", "owner")

    @property
    def github_repo(self) -> str | None:
        # Any form project creation accepts, e.g., www. or http://
        parsed = urlparse(self.git_repo_url or "")
        if parsed.hostname not in ("github.com", "www.github.com"):
            return None
        return parsed.path.strip("/").removesuffix(".git") or None


class ProjectPublic(ProjectBase):
    id: uuid.UUID
    owner_account_id: uuid.UUID
    owner_account_name: str
    owner_account_display_name: str
    owner_account_type: str
    current_user_access: Literal["read", "write", "admin", "owner"] | None = (
        None
    )
    superproject_id: uuid.UUID | None = None
    subproject_name: str | None = None
    public_collab: Literal["off", "comment", "suggest"] = "suggest"

    @model_validator(mode="before")
    @classmethod
    def use_address_as_name(cls, data: Any) -> Any:
        # A subproject has no name of its own, so it goes by its address.
        # Only these fields, since a subclass's may be named like a
        # relationship, e.g., 'superproject', and are filled in separately.
        if isinstance(data, Project):
            return {
                field: getattr(data, field)
                for field in ProjectPublic.model_fields
                if hasattr(data, field)
            } | {"name": data.address}
        return data


class ProjectsPublic(SQLModel):
    data: list[ProjectPublic]
    count: int


class ProjectPost(ProjectBase):
    name: str = Field(min_length=3, max_length=255)
    # Optional only when an Overleaf project is named below, since the title
    # is then read from its main document
    title: str | None = Field(default=None, min_length=3, max_length=255)
    description: str | None = Field(
        default=None, min_length=0, max_length=2048
    )
    is_public: bool = Field(default=False)
    git_repo_url: str | None = Field(max_length=2048, default=None)
    template: str | None = None
    git_repo_exists: bool | None = None
    # Whether a project made from a template keeps the template's commits.
    # Off by default: the new project's history starts with itself.
    keep_template_history: bool = False
    # Create the Git repo with no commits, for a project that already has
    # its own history to push, e.g., one connected with 'calkit update hub'.
    # A scaffolded repo shares no history with it, so its push is rejected.
    empty_repo: bool = False
    # An Overleaf project to take the title from, when none is given
    overleaf_project_url: str | None = Field(default=None, max_length=2048)


class UserProjectAccess(SQLModel, table=True):
    """A user's access to a project.

    Unifies native Calkit membership (granted via invite links; ``role_id``
    set) and access derived from the project's GitHub repo (``github_access``,
    the permission GitHub reports, cached here). A row may carry either or both:
    ``role_id`` is the effective Calkit level and takes precedence, while
    ``github_access`` is retained to surface drift between GitHub and Calkit. A
    row with both null is a cached "GitHub grants no access" result.
    """

    user_id: uuid.UUID = Field(foreign_key="user.id", primary_key=True)
    project_id: uuid.UUID = Field(foreign_key="project.id", primary_key=True)
    # Calkit-native granted level (e.g. from an invite). None when access is
    # only GitHub-derived. Capped at admin by the API (never owner).
    role_id: int | None = Field(
        default=None, ge=min(ROLE_IDS.values()), le=max(ROLE_IDS.values())
    )
    # The permission GitHub reports for this user on the repo ("read"/"write"/
    # "admin"), or None if GitHub grants none. Cache and drift signal.
    github_access: str | None = Field(default=None, max_length=32)
    invited_by_user_id: uuid.UUID | None = Field(
        default=None, foreign_key="user.id"
    )
    # The link that granted ``role_id``, if one did, e.g., to see who joined
    # by a link, or take back what a link granted
    link_id: uuid.UUID | None = Field(
        default=None, foreign_key="projectaccesslink.id", ondelete="SET NULL"
    )
    created: datetime = Field(default_factory=utcnow)
    updated: datetime = Field(
        default_factory=utcnow,
        sa_column_kwargs=dict(
            server_onupdate=sqlalchemy.func.now(),
            server_default=sqlalchemy.func.now(),
        ),
    )
    # Relationships (user_id disambiguated from the invited_by_user_id FK)
    user: User = Relationship(
        back_populates="project_access",
        sa_relationship_kwargs={"foreign_keys": "[UserProjectAccess.user_id]"},
    )
    project: Project = Relationship(back_populates="user_access_records")

    @computed_field
    @property
    def role_name(self) -> str | None:
        return ROLE_NAMES[self.role_id] if self.role_id is not None else None


class Feedback(SQLModel, table=True):
    """A message a user sent from the in-app help form.

    Stored rather than only emailed: email is fire-and-forget, and a relay
    that's misconfigured or down would otherwise lose the message and tell
    the user their feedback failed. The row is the record; the email is a
    notification about it.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="user.id", index=True)
    kind: str = Field(default="feedback", max_length=32)
    message: str = Field(max_length=5000)
    # Where the user was when they sent it, so a bug report doesn't cost a
    # round trip to ask which page.
    page: str | None = Field(default=None, max_length=2048)
    created: datetime = Field(default_factory=utcnow)
    resolved: bool = Field(default=False)
    # Relationships
    user: User = Relationship(back_populates="feedback")


class FeedbackPublic(SQLModel):
    id: uuid.UUID
    kind: str
    message: str
    page: str | None
    created: datetime
    resolved: bool
    user_email: str
    user_full_name: str | None


class FeedbackPatch(SQLModel):
    resolved: bool


class UserOnboardingFlag(SQLModel, table=True):
    """A checklist step a user has dismissed or marked done by hand.

    The onboarding checklists themselves are derived from real state --
    whether the project has questions, an environment, a pipeline that has
    run -- so nothing here decides whether a step is complete. This table
    only holds what that state can't answer: a step done off-hub (an editor
    extension installed), and a checklist the user is finished with.

    ``project_id`` is null for the account-level checklist. Postgres treats
    nulls as distinct in a unique constraint, so the account-level rows
    aren't actually deduped by it; the API checks before inserting and reads
    collapse to a set, which makes a duplicate harmless either way.
    """

    __table_args__ = (
        sqlalchemy.UniqueConstraint(
            "user_id",
            "project_id",
            "step",
            name="uq_useronboardingflag_user_project_step",
        ),
    )
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="user.id", index=True)
    project_id: uuid.UUID | None = Field(
        foreign_key="project.id", default=None
    )
    step: str = Field(min_length=1, max_length=64)
    created: datetime = Field(default_factory=utcnow)
    # Relationships
    user: User = Relationship(back_populates="onboarding_flags")
    project: Union["Project", None] = Relationship(
        back_populates="onboarding_flags"
    )


class ProjectDvcPush(SQLModel, table=True):
    """A batch of DVC objects a user pushed to a project's storage.

    Object uploads arrive one file at a time, and a push of a directory
    can be hundreds of them, so a row stands for a burst rather than a
    file: an upload within a few minutes of the user's last one bumps
    ``updated`` and the count instead of adding a row. That's enough for
    the project's activity feed to say "pushed 12 files", which is what
    a reader wants to know, without a row per object.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    project_id: uuid.UUID = Field(foreign_key="project.id", index=True)
    user_id: uuid.UUID = Field(foreign_key="user.id")
    created: datetime = Field(default_factory=utcnow)
    updated: datetime = Field(default_factory=utcnow)
    n_files: int = Field(default=1)
    # Relationships
    project: "Project" = Relationship(back_populates="dvc_pushes")
    user: User = Relationship(back_populates="dvc_pushes")


class StorageResource(SQLModel, table=True):
    """External storage connected to an account, e.g., an HF bucket.

    Storage dedicated to one project, e.g., an HF bucket of its own, has a
    ``project_id``, and holds that project's DVC objects at its root.
    Otherwise, it's a namespace that projects owned by the account can use,
    each under its own ``{owner}/{project}`` folder. The credential used to reach
    it is the external credential of the user who connected it, so it's
    deleted with that user, since it can't be reached without them.
    """

    __table_args__ = (
        sqlalchemy.UniqueConstraint(
            "owner_account_id",
            "name",
            name="uq_storageresource_owner_account_name",
        ),
    )
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_account_id: uuid.UUID = Field(
        foreign_key="account.id", index=True, ondelete="CASCADE"
    )
    project_id: uuid.UUID | None = Field(
        default=None, foreign_key="project.id", index=True, ondelete="CASCADE"
    )
    # Only namespace storage has a name, which projects select it by
    name: str | None = Field(default=None, min_length=2, max_length=64)
    # "hf-bucket", "box-folder", or "s3-bucket"
    kind: str = Field(max_length=32)
    # For HF buckets, the bucket ID, i.e., ``{namespace}/{bucket_name}``,
    # for Box, the ID of the ``Calkit`` folder, and for S3, the bucket and
    # any prefix in it, e.g., ``{bucket}/{prefix}``
    bucket: str = Field(max_length=255)
    credential_user_id: uuid.UUID = Field(
        foreign_key="user.id", ondelete="CASCADE"
    )
    # For services a user can connect more than once, e.g., S3 with
    # different keys, which of their credentials reaches it
    credential_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="userexternalcredential.id",
        index=True,
        ondelete="CASCADE",
    )
    # E.g., an S3 bucket's region, which presigned URLs are signed for
    region: str | None = Field(default=None, max_length=64)
    # Read-only storage is only read from, never written to, e.g., an S3
    # bucket shared with read-only keys
    read_only: bool = Field(default=False)
    created: datetime = Field(default_factory=utcnow)
    # Relationships
    owner_account: Account = Relationship()
    credential_user: User = Relationship()
    credential: UserExternalCredential | None = Relationship()


class ProjectStorageHistory(SQLModel, table=True):
    """Every storage resource a project has used for DVC objects.

    Objects aren't moved when a project switches storage, so reads fall
    back through these (and the hub's own storage) to find older objects.
    """

    project_id: uuid.UUID = Field(
        foreign_key="project.id", primary_key=True, ondelete="CASCADE"
    )
    storage_resource_id: uuid.UUID = Field(
        foreign_key="storageresource.id", primary_key=True, ondelete="CASCADE"
    )
    first_used: datetime = Field(default_factory=utcnow)
    # Relationships
    project: "Project" = Relationship(back_populates="storage_history")
    storage_resource: StorageResource = Relationship()


class ProjectFormerLocation(SQLModel, table=True):
    """Where a project was before it was moved or renamed in its repo.

    Links to its old address lead to it as long as nothing else has that
    address, and commits from before the move are read in its old folder.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    project_id: uuid.UUID = Field(
        foreign_key="project.id", index=True, ondelete="CASCADE"
    )
    # The project it was nested in and its name there, or None for a project
    # of its own, which keeps its name when its folder moves
    superproject_id: uuid.UUID | None = Field(
        default=None, foreign_key="project.id", index=True, ondelete="CASCADE"
    )
    subproject_name: str | None = Field(default=None, max_length=255)
    path: str = Field(max_length=512)
    # The commit on the default branch that took it out of that folder, or
    # None if it was only renamed, or its move was undone by a force push
    commit_sha: str | None = Field(default=None, max_length=64)
    created: datetime = Field(default_factory=utcnow)


class ProjectPipelineRun(SQLModel, table=True):
    """A run of a project's pipeline, wherever it ran.

    The ID is ours, so a run is named the same way wherever it runs, e.g.,
    on GitHub Actions now and a linked machine later, with the location's
    own ID beside it.
    """

    __table_args__ = (
        sqlalchemy.UniqueConstraint("project_id", "github_run_id"),
    )
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    project_id: uuid.UUID = Field(
        foreign_key="project.id", index=True, ondelete="CASCADE"
    )
    location: str = "github-actions"
    status: str = "queued"
    created: datetime = Field(default_factory=utcnow)
    started: datetime | None = None
    finished: datetime | None = None
    git_rev: str | None = None
    branch: str | None = None
    # Who started it from Calkit, if it was
    started_by_user_id: uuid.UUID | None = Field(
        default=None, foreign_key="user.id", ondelete="SET NULL"
    )
    # Who started it, as the location names them, e.g., a GitHub username
    started_by: str | None = None
    url: str | None = None
    # By file name
    github_workflow: str | None = None
    # Unknown for one just started, until GitHub lists it
    github_run_id: int | None = Field(
        default=None, sa_type=sqlalchemy.BigInteger
    )
    # Relationships
    project: Project = Relationship(back_populates="pipeline_runs")


class OnboardingFlags(SQLModel):
    """Every onboarding flag a user has set, in one response.

    Both checklists are read on pages that are already fetching plenty, so
    they share a single query rather than each adding one: ``account`` holds
    the account-level steps, and ``projects`` maps a project ID to the steps
    flagged on it.
    """

    account: list[str] = []
    projects: dict[str, list[str]] = {}
    # The user's earliest-created project, where first-project tips show
    first_project_id: uuid.UUID | None = None


class OnboardingFlagPost(SQLModel):
    step: str = Field(min_length=1, max_length=64)
    project_id: uuid.UUID | None = None


class DvcPipelineStage(SQLModel):
    cmd: str
    deps: list[str] | None = None
    outs: list[str | dict[str, dict]] | None = None
    desc: str | None = None
    meta: dict | None = None
    wdir: str | None = None


class DvcForeachStage(SQLModel):
    foreach: list[str] | str
    do: DvcPipelineStage


class StageStatus(SQLModel):
    status: Literal[
        "up-to-date", "stale", "not-run", "unknown", "always-run", "frozen"
    ]
    modified_command: bool = False
    modified_inputs: list[str] = Field(default_factory=list)
    modified_outputs: list[str] = Field(default_factory=list)
    missing_outputs: list[str] = Field(default_factory=list)


class Pipeline(SQLModel):
    mermaid: str
    # Set when the pipeline is invalid, e.g. two stages writing overlapping
    # outputs. The rest of this response still describes what's declared, so
    # the page can show the stages alongside an explanation instead of
    # failing outright.
    error: str | None = None
    dvc_stages: dict[str, DvcPipelineStage | DvcForeachStage]
    dvc_yaml: str
    calkit_yaml: str | None
    # Stages declared in calkit.yaml, which is a subset of dvc_stages: the
    # compiled pipeline also contains stages Calkit generates (LaTeX diffs)
    # and any hand-written dvc.yaml ones. Only these can be edited.
    ck_stages: list[str] = Field(default_factory=list)
    stage_statuses: dict[str, StageStatus] = Field(default_factory=dict)
    status: Literal["up-to-date", "stale", "unknown"] = "unknown"


class PipelineYaml(SQLModel):
    """The project's whole pipeline, as editable YAML.

    The YAML is the ``pipeline:`` block of calkit.yaml, exactly as the
    pipeline page shows it -- same key order, same comments.
    """

    yaml: str


class PipelinePut(SQLModel):
    yaml: str
    message: str | None = None


class PipelineStage(SQLModel):
    """One stage of the Calkit pipeline, as editable YAML.

    The YAML is the stage's body only (no name key), exactly as it sits in
    calkit.yaml -- same key order, same comments.
    """

    name: str
    yaml: str


class PipelineStagePut(SQLModel):
    yaml: str
    message: str | None = None


class PipelineStageEdit(SQLModel):
    """A stage edit to compute, against the editor's unsaved content.

    The YAML is what's in the editor rather than what's committed, so
    re-detecting right after changing ``target_path`` looks at the new
    target.
    """

    yaml: str


class PipelineStageEdited(SQLModel):
    """The stage after an edit, plus what the edit touched.

    ``changed`` is what the user should see happened: the inputs added, or
    the default-valued keys removed.
    """

    yaml: str
    changed: list[str]


class Question(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    project_id: uuid.UUID = Field(foreign_key="project.id")
    number: int
    question: str
    # Relationships
    project: Project = Relationship(back_populates="questions")


class Figure(SQLModel):
    path: str
    title: str
    description: str | None = None
    stage: str | None = None
    stage_status: StageStatus | None = None
    dataset: str | None = None
    content: str | None = None  # Base64 encoded
    url: str | None = None
    # A base64 WebP preview, sent instead of `content` to a caller that only
    # needs to draw the figure small. Its media type is fixed, so a client
    # renders it as `data:image/webp;base64,<thumbnail>`.
    thumbnail: str | None = None  # Base64 encoded WebP
    comment_count: int = 0
    storage: Literal["git", "dvc", "dvc-zip"] | None = None
    # TODO: Link to a dataset, or does the pipeline do that?
    # TODO: Add content, or maybe we can just get from Git contents via path?


class Result(SQLModel):
    path: str
    title: str
    description: str | None = None
    stage: str | None = None
    # Which value inside the file this result is; null means the whole file.
    # Several results can share a path with different keys.
    key: str | None = None
    # What documents can refer to it by, instead of its path
    name: str | None = None
    stage_status: StageStatus | None = None


class ProvenanceStep(SQLModel):
    """A path on the way back from an artifact, and the stage producing it."""

    path: str
    stage: str | None = None


class ProvenanceGap(SQLModel):
    """Something nothing records the origin of, and the chain to it."""

    path: str
    steps: list[ProvenanceStep] = Field(default_factory=list)
    # Imported, but from somewhere only described, which nobody can check
    unchecked: bool = False


class ProvenanceUse(SQLModel):
    """Something a stage makes from a path, e.g., a figure from data."""

    path: str
    stage: str
    # What it is, if declared or it looks like one, e.g., "figure", or a
    # document a stage builds, e.g., a PDF from Markdown
    kind: (
        Literal[
            "figure", "publication", "document", "table", "result", "dataset"
        ]
        | None
    ) = None
    title: str | None = None


class Provenance(SQLModel):
    """Where an artifact, or one value inside a results file, came from."""

    path: str
    key: str | None = None
    exists: bool = False
    # JSON-able, so a key can name a subtree as well as a number
    value: Any = None
    value_error: str | None = None
    stage: str | None = None
    stage_kind: str | None = None
    # The app an export stage runs, e.g., Inkscape
    stage_app: str | None = None
    # What to open to change it: the stage's script, notebook, or document
    source: str | None = None
    command: str | None = None
    # What a manual step says to do
    message: str | None = None
    inputs: list[str] = Field(default_factory=list)
    # The stages that use it as an input or DVC dep
    input_to_stages: list[str] = Field(default_factory=list)
    # What those stages make from it
    used_in: list[ProvenanceUse] = Field(default_factory=list)
    stage_status: StageStatus | None = None
    stale_reason: Literal["pipeline", "frozen"] | None = None
    # Where a copy, e.g., one a map-paths stage put beside a document, came
    # from, and the stage that copied it; the rest describes the original
    copied_from: str | None = None
    copy_stage: str | None = None
    # What calkit.yaml says about an artifact no stage produces: where it
    # was imported from, or who created it, possibly recorded for a folder
    # it's in
    origin: str | None = None
    origin_url: str | None = None
    origin_path: str | None = None
    # Imported from a Git repo or another project, so it can be updated
    # from there, and whether there's anything newer, if that's known
    updatable: bool = False
    update_available: bool | None = None
    # Data behind it that nothing records the origin of, however far back
    gaps: list[ProvenanceGap] = Field(default_factory=list)


class Table(SQLModel):
    """Tabular data the project publishes, resolved for display.

    Carries content like a figure does rather than metadata alone: a table
    is only useful once its rows can be read, and the files are small
    enough to inline. Large or DVC-tracked ones come back as a ``url``
    instead, exactly as figures do.
    """

    path: str
    title: str
    description: str | None = None
    stage: str | None = None
    stage_status: StageStatus | None = None
    content: str | None = None  # Base64 encoded
    url: str | None = None
    storage: Literal["git", "dvc", "dvc-zip"] | None = None


class CommentHighlight(BaseModel):
    """Portable anchor for a highlighted region within an artifact.

    Currently used for PDF text highlights (react-pdf-highlighter format).
    ``position`` and ``content`` are kept as free-form dicts so the schema
    can accommodate future anchor types (image regions, notebook cells, etc.)
    without a migration.
    """

    position: dict
    content: dict = Field(default_factory=dict)


class ProjectComment(SQLModel, table=True):
    """A unified comment on any project artifact or on the project itself.

    ``artifact_type`` is one of 'figure', 'publication', 'notebook', 'file',
    or None for a project-level comment. ``artifact_path`` is the repo-relative
    path of the artifact (None for project-level comments).

    ``highlight`` carries a portable anchor position and is only populated for
    comments tied to a specific region (e.g., a PDF text selection). See
    ``CommentHighlight`` for the schema.

    ``parent_id`` enables flat one-level threading: replies point to the
    top-level comment. No nested replies are stored beyond one level in the UI,
    though the schema permits it for future use.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    project_id: uuid.UUID = Field(foreign_key="project.id")
    user_id: uuid.UUID = Field(foreign_key="user.id")
    created: datetime = Field(default_factory=utcnow)
    updated: datetime = Field(default_factory=utcnow)
    comment: str = Field(
        sa_column=sqlalchemy.Column(sqlalchemy.Text, nullable=False)
    )
    artifact_path: str | None = Field(default=None, max_length=512)
    artifact_type: str | None = Field(default=None, max_length=50)
    # Artifact highlight, e.g., for publication comments.
    # Stored as a plain dict (JSON column); CommentHighlight is used only for
    # input validation in ProjectCommentPost. sa_column bypasses SQLModel's
    # Pydantic coercion layer so the Python type must match what psycopg
    # serializes — i.e. dict, not a Pydantic model.
    highlight: dict | None = Field(
        default=None,
        sa_column=sqlalchemy.Column(sqlalchemy.JSON, nullable=True),
    )
    # Parent comment ID for threaded replies (one level deep in the UI)
    parent_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="projectcomment.id",
    )
    external_url: str | None = Field(default=None, max_length=2048)
    resolved: datetime | None = Field(default=None)
    # Git context at the time the comment was posted
    git_ref: str | None = Field(default=None, max_length=256)
    git_rev: str | None = Field(default=None, max_length=40)
    # When the thread was moved into the source of the LaTeX document it's
    # on, after which it's kept there rather than here
    moved_to_source: datetime | None = Field(default=None)
    # Relationships
    user: User = Relationship(back_populates="project_comments")
    project: Project = Relationship(back_populates="project_comments")

    @computed_field
    @property
    def user_github_username(self) -> str | None:
        return self.user.github_username

    @computed_field
    @property
    def user_full_name(self) -> str | None:
        return self.user.full_name

    @computed_field
    @property
    def user_email(self) -> str:
        return self.user.email


class ProjectCommentPost(SQLModel):
    comment: str
    artifact_path: str | None = None
    artifact_type: str | None = None
    highlight: CommentHighlight | None = None
    create_github_issue: bool = True
    parent_id: uuid.UUID | None = None
    git_ref: str | None = None


class ProjectCommentPatch(SQLModel):
    resolved: bool


class Notification(SQLModel, table=True):
    """In-app notification delivered to a user when a comment is posted on
    their project (or a project they collaborate on).

    Designed to be lightweight: no fan-out to external services here.
    ``link`` stores a frontend URL (e.g., ``/owner/project/publications?path=…``)
    so the notification can deep-link directly to the relevant item.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="user.id")
    project_id: uuid.UUID = Field(foreign_key="project.id")
    project_comment_id: uuid.UUID | None = Field(
        default=None, foreign_key="projectcomment.id"
    )
    # Human-readable message, e.g., "Alice commented on pub.pdf"
    message: str = Field(max_length=500)
    # Frontend deep-link, e.g., "/owner/project/publications?path=pub.pdf"
    link: str = Field(max_length=2048)
    # None = unread; set to the timestamp when the user reads it
    read: datetime | None = Field(default=None)
    created: datetime = Field(default_factory=utcnow)
    # Relationships
    user: User = Relationship(back_populates="notifications")
    project: Project = Relationship(back_populates="notifications")


# Release-related models live in ``app.models.releases`` (imported into the
# ``app.models`` namespace via ``__init__``); ``Project.releases`` above refers
# to ``Release`` there by its registered name.


class DatasetBase(SQLModel):
    path: str = Field(primary_key=True)
    # Full path to origin project and dataset, if this is imported
    imported_from: str | None = None
    title: str | None = None
    tabular: bool | None = None
    stage: str | None = None
    description: str | None = None
    url: str | None = None  # To allow for downloads?


class Dataset(DatasetBase, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    # Project in which is was created
    project_id: uuid.UUID = Field(foreign_key="project.id", primary_key=True)
    # TODO: Track version somehow, and link to DVC remote MD5?
    # TODO: Is this a directory of files?
    # TODO: Track size? -- basically all DVC properties
    # Relationships
    project: Project = Relationship(back_populates="datasets")


class DatasetPublic(DatasetBase):
    """A dataset as the API returns it, with its provenance spelled out.

    The table keeps ``imported_from`` as a project path for the one kind of
    import the hub can resolve itself; the structured origin (DOI, URL, Git
    repo, project) and the creators come straight from calkit.yaml, which
    is where they're authored.
    """

    id: uuid.UUID
    project_id: uuid.UUID
    imported_from_info: dict[str, Any] | None = None
    created_by: list[dict[str, Any]] | None = None


class DVCOut(BaseModel):
    md5: str
    size: int
    hash: str = "md5"
    path: str
    remote: str
    push: bool = False


class DVCImport(BaseModel):
    """The necessary information to import a DVC object, which can be saved to
    a .dvc file.

    For example:

        outs:
          - md5: 46ce259ab949ecb23751eb88ec753ff2
            size: 83344240
            hash: md5
            path: time-ave-profiles.h5
            remote: calkit:petebachant/boundary-layer-turbulence-modeling
            push: false

    Note this is different from the file that would be produced by
    ``dvc import``, since they bundle in Git repo information to fetch from
    the original project's remote.

    """

    outs: list[DVCOut]


class GitImport(BaseModel):
    files: list[str]


class DatasetForImport(DatasetBase):
    dvc_import: DVCImport | None = None
    git_import: GitImport | None = None
    git_rev: str


class ImportedDataset(SQLModel):
    """A dataset imported into a project in a read-only fashion."""

    project_id: uuid.UUID = Field(foreign_key="project.id", primary_key=True)
    dataset_id: uuid.UUID = Field(foreign_key="dataset.id", primary_key=True)


class OverleafLink(SQLModel, table=True):
    """An index of a folder in a project synced with an Overleaf project.

    The link itself lives in the project's Git repo, under ``overleaf_sync``
    in calkit.yaml, which stays the source of truth. This table only indexes
    it, so an Overleaf project ID can be resolved back to the Calkit
    projects that sync with it without reading every repo.
    """

    project_id: uuid.UUID = Field(foreign_key="project.id", primary_key=True)
    path: str = Field(primary_key=True)
    overleaf_project_id: str = Field(index=True, max_length=255)
    updated: datetime = Field(default_factory=utcnow)
    # Relationships
    project: Project = Relationship(back_populates="overleaf_links")


class ProjectAccessLink(SQLModel, table=True):
    """A secret link to a project, or part of it, giving the access its
    ``ProjectPartAccess`` rows say, or, once used by someone signed in, a
    role on the whole project, e.g., an invitation to collaborate.

    One for a single person, e.g., a PI asked to review a draft, keeps their
    name and email, so they needn't sign in or say who they are. Only its
    token's hash is kept, to look it up, and the token encrypted, so whoever
    made it can copy it again.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    project_id: uuid.UUID = Field(foreign_key="project.id", index=True)
    created_by_user_id: uuid.UUID | None = Field(
        default=None, foreign_key="user.id", ondelete="SET NULL"
    )
    token_hash: str = Field(unique=True, index=True, max_length=64)
    token_encrypted: str | None = Field(default=None, max_length=512)
    # Who can use it: anyone with it, anyone signed in to Calkit, or someone
    # signed in with the recipient's verified email
    identity: Literal["anyone", "account", "verified"] = Field(
        default="account", sa_type=sqlalchemy.String(16)
    )
    recipient_name: str | None = Field(default=None, max_length=255)
    recipient_email: str | None = Field(default=None, max_length=320)
    # The role on the whole project it grants once used, if any
    role_id: int | None = Field(
        default=None, ge=min(ROLE_IDS.values()), le=max(ROLE_IDS.values())
    )
    # The todo it was made for, if any, e.g., an ask to review a draft
    todo_id: uuid.UUID | None = Field(
        default=None, foreign_key="todo.id", ondelete="SET NULL"
    )
    expires: datetime | None = None
    max_uses: int | None = None
    use_count: int = 0
    revoked: bool = False
    created: datetime = Field(default_factory=utcnow)
    updated: datetime = Field(default_factory=utcnow)
    # Relationships
    project: Project = Relationship(back_populates="access_links")
    created_by: User | None = Relationship(
        sa_relationship_kwargs={
            "foreign_keys": "[ProjectAccessLink.created_by_user_id]"
        }
    )
    part_access: list["ProjectPartAccess"] = Relationship(
        back_populates="link",
        cascade_delete=True,
        sa_relationship_kwargs={"foreign_keys": "[ProjectPartAccess.link_id]"},
    )


class ProjectPartAccess(SQLModel, table=True):
    """Access to part of a project, e.g., to comment on a document, for a
    user, or for whoever has a link, granted when a todo asking for that work
    is sent, until it expires.

    A whole project's access is ``UserProjectAccess``, one row per user and
    project, which these would break.
    """

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    project_id: uuid.UUID = Field(foreign_key="project.id", index=True)
    # The project, a document, which covers the files in its folder, or a
    # folder
    target_kind: Literal["project", "document", "path"] = Field(
        default="document", sa_type=sqlalchemy.String(16)
    )
    target_path: str | None = Field(default=None, max_length=1024)
    action: Literal["view", "comment", "suggest", "edit"] = Field(
        default="comment", sa_type=sqlalchemy.String(16)
    )
    # Whether comments go straight into the source, rather than waiting on
    # the hub for a writer to accept them
    trusted: bool = False
    # Whether what they suggest is saved in a fork of their own, which
    # needs them signed in with GitHub, rather than on a branch in the
    # project's repo, so its CI treats it as any outsider's, e.g., without
    # the repo's secrets
    in_fork: bool = Field(
        default=False,
        sa_column_kwargs={"server_default": sqlalchemy.false()},
    )
    user_id: uuid.UUID | None = Field(
        default=None, foreign_key="user.id", ondelete="CASCADE", index=True
    )
    link_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="projectaccesslink.id",
        ondelete="CASCADE",
        index=True,
    )
    # The link a user got theirs by using, so revoking it takes theirs too
    via_link_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="projectaccesslink.id",
        ondelete="CASCADE",
        index=True,
    )
    todo_id: uuid.UUID | None = Field(
        default=None, foreign_key="todo.id", ondelete="SET NULL"
    )
    granted_by_user_id: uuid.UUID | None = Field(
        default=None, foreign_key="user.id", ondelete="SET NULL"
    )
    expires: datetime | None = None
    created: datetime = Field(default_factory=utcnow)
    # Relationships
    link: ProjectAccessLink | None = Relationship(
        back_populates="part_access",
        sa_relationship_kwargs={"foreign_keys": "[ProjectPartAccess.link_id]"},
    )

    def covers_path(self, path: str | None) -> bool:
        """Whether it covers a path in its project: a document covers the
        files in its folder, e.g., what it includes, and a folder, what's
        in it. Without a path, any counts.
        """
        if path is None or self.target_kind == "project":
            return True
        target = posixpath.normpath(self.target_path or ".")
        root = (
            target if self.target_kind == "path" else posixpath.dirname(target)
        )
        return (
            root in ("", ".") or path == target or path.startswith(f"{root}/")
        )


class Todo(SQLModel, table=True):
    """Something someone has to do on a project, like a GitHub issue and
    pull request flattened into one: a plain ask, e.g., to review a draft or
    try another fit, a comment to address, or suggested changes to review.

    One person owns it, or, with no assignee, the project's writers. Its
    conversation is its replies. A comment from someone untrusted waits on
    the hub until a writer accepts it into the source, or rejects it, so it
    never enters the project's history.
    """

    __table_args__ = (
        sqlalchemy.UniqueConstraint(
            "project_id", "number", name="uq_todo_project_number"
        ),
    )
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    project_id: uuid.UUID = Field(foreign_key="project.id", index=True)
    # Counted per project, e.g., 12 for #12
    number: int
    title: str | None = Field(default=None, max_length=255)
    body: str | None = Field(
        default=None, sa_column=sqlalchemy.Column(sqlalchemy.Text)
    )
    due: datetime | None = None
    # What it's about, addressed as named entities are, e.g., section
    # "conclusion" of "paper/paper.tex", which may not exist yet
    target_kind: str | None = Field(default=None, max_length=32)
    target_path: str | None = Field(default=None, max_length=1024)
    target_key: str | None = Field(default=None, max_length=255)
    # What it carries, if anything beyond the ask
    kind: Literal["comment", "suggestion"] | None = Field(
        default=None, sa_type=sqlalchemy.String(16)
    )
    # The todo it answers, e.g., the ask a PI's comment answers
    parent_id: uuid.UUID | None = Field(
        default=None, foreign_key="todo.id", ondelete="SET NULL", index=True
    )
    # Who made it: a user, whoever a link was for, or someone answering a
    # link anyone can, by the name and email they gave, which stay on the
    # hub, and a secret their browser keeps until they sign in
    created_by_user_id: uuid.UUID | None = Field(
        default=None, foreign_key="user.id", ondelete="SET NULL", index=True
    )
    link_id: uuid.UUID | None = Field(
        default=None, foreign_key="projectaccesslink.id", ondelete="SET NULL"
    )
    guest_name: str | None = Field(default=None, max_length=255)
    guest_email: str | None = Field(default=None, max_length=320)
    secret_hash: str | None = Field(default=None, max_length=64, index=True)
    # Who owns it: a user, an email until they sign up with it, or, with
    # neither, the project's writers
    assignee_user_id: uuid.UUID | None = Field(
        default=None, foreign_key="user.id", ondelete="SET NULL", index=True
    )
    assignee_email: str | None = Field(default=None, max_length=320)
    # Whose turn it is in its conversation
    waiting_on: Literal["assignee", "creator"] = Field(
        default="assignee", sa_type=sqlalchemy.String(16)
    )
    status: Literal["open", "done", "dismissed"] = Field(
        default="open", sa_type=sqlalchemy.String(16)
    )
    # How far along it is while open, for a board's lanes; awaiting input
    # is told by whose turn it is, and done by its status
    stage: Literal["backlog", "ready", "in_progress"] = Field(
        default="ready",
        sa_type=sqlalchemy.String(16),
        sa_column_kwargs={"server_default": "ready"},
    )
    closed: datetime | None = None
    reminded: datetime | None = None
    # The document a comment was made on, e.g., a PDF, or a suggestion
    # started on, and the source file a comment goes in
    doc_path: str | None = Field(default=None, max_length=1024)
    path: str | None = Field(default=None, max_length=1024)
    # Where a comment goes: a line and the text there it's about, or text
    # selected in a PDF, found again when it's written in
    anchor: dict = Field(
        default_factory=dict,
        sa_column=sqlalchemy.Column(
            sqlalchemy.JSON, nullable=False, server_default="{}"
        ),
    )
    # A thread in the source a comment replies to, by its ID
    thread_id: str | None = Field(default=None, max_length=64)
    # Pending on the hub, in the source, or rejected
    comment_state: Literal["pending", "in_source", "rejected"] | None = Field(
        default=None, sa_type=sqlalchemy.String(16)
    )
    # A suggestion's branch, the repo it's in, e.g., a fork, once pushed, and
    # its pull request, or straight to the default branch
    branch: str | None = Field(default=None, max_length=255)
    repo: str | None = Field(default=None, max_length=255)
    pr_number: int | None = None
    # Whether its pull request can't merge, e.g., the default branch
    # changed the same lines since
    pr_conflicts: bool = Field(
        default=False,
        sa_column_kwargs={"server_default": sqlalchemy.false()},
    )
    # The GitHub issue it was made from, kept in step with it
    issue_number: int | None = None
    direct: bool = False
    commit_shas: list[str] = Field(
        default_factory=list,
        sa_column=sqlalchemy.Column(
            sqlalchemy.JSON, nullable=False, server_default="[]"
        ),
    )
    suggestion_state: (
        Literal["draft", "submitted", "merged", "closed"] | None
    ) = Field(default=None, sa_type=sqlalchemy.String(16))
    created: datetime = Field(default_factory=utcnow)
    updated: datetime = Field(default_factory=utcnow)
    # Relationships
    project: Project = Relationship(back_populates="todos")
    created_by: User | None = Relationship(
        sa_relationship_kwargs={"foreign_keys": "[Todo.created_by_user_id]"}
    )
    assignee: User | None = Relationship(
        sa_relationship_kwargs={"foreign_keys": "[Todo.assignee_user_id]"}
    )
    link: ProjectAccessLink | None = Relationship(
        sa_relationship_kwargs={"foreign_keys": "[Todo.link_id]"}
    )
    replies: list["TodoReply"] = Relationship(
        back_populates="todo", cascade_delete=True
    )


class TodoReply(SQLModel, table=True):
    """A message in a todo's conversation, e.g., a question, an answer, or
    "Done"."""

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    todo_id: uuid.UUID = Field(
        foreign_key="todo.id", ondelete="CASCADE", index=True
    )
    user_id: uuid.UUID | None = Field(
        default=None, foreign_key="user.id", ondelete="SET NULL"
    )
    link_id: uuid.UUID | None = Field(
        default=None, foreign_key="projectaccesslink.id", ondelete="SET NULL"
    )
    guest_name: str | None = Field(default=None, max_length=255)
    body: str = Field(
        sa_column=sqlalchemy.Column(sqlalchemy.Text, nullable=False)
    )
    # Its comment on the GitHub issue the todo is mirrored to
    issue_comment_id: int | None = Field(
        default=None, sa_type=sqlalchemy.BigInteger
    )
    created: datetime = Field(default_factory=utcnow)
    # Relationships
    todo: Todo = Relationship(back_populates="replies")
    user: User | None = Relationship()
    link: ProjectAccessLink | None = Relationship()


class ProjectGoogleFile(SQLModel, table=True):
    """A Google Drive file linked to a project, e.g., a Google Slides
    presentation its pipeline exports, and who linked it.

    The project's calkit.yaml says what's done with the file. This records
    whose Google account reaches it, since Calkit can only open files a
    user created or opened with Calkit, so everyone with access to the
    project reaches the file through the account of whoever linked it.
    """

    project_id: uuid.UUID = Field(foreign_key="project.id", primary_key=True)
    file_id: str = Field(primary_key=True, max_length=255)
    user_id: uuid.UUID = Field(foreign_key="user.id", ondelete="CASCADE")
    created: datetime = Field(default_factory=utcnow)
    # Whether Calkit let anyone with its link view it, so only that sharing
    # is stopped when the project is made private
    made_public: bool = False
    # Relationships
    project: Project = Relationship(back_populates="google_files")
    user: User = Relationship()
    grants: list["ProjectGoogleFileGrant"] = Relationship(
        back_populates="file", cascade_delete=True
    )


class ProjectGoogleFileGrant(SQLModel, table=True):
    """Edit access to a project's Google file that Calkit gave one of its
    users in Google Drive, so it can be taken back when they leave.

    Access someone already had isn't recorded, so it's never taken away.
    """

    __table_args__ = (
        sqlalchemy.ForeignKeyConstraint(
            ["project_id", "file_id"],
            ["projectgooglefile.project_id", "projectgooglefile.file_id"],
            ondelete="CASCADE",
        ),
    )
    project_id: uuid.UUID = Field(primary_key=True)
    file_id: str = Field(primary_key=True, max_length=255)
    user_id: uuid.UUID = Field(
        foreign_key="user.id", primary_key=True, ondelete="CASCADE"
    )
    # Drive's ID for the permission, which is the same for every project
    # sharing the file with that account
    permission_id: str = Field(max_length=255)
    created: datetime = Field(default_factory=utcnow)
    # Relationships
    file: ProjectGoogleFile = Relationship(back_populates="grants")
    user: User = Relationship()


class FileLock(SQLModel, table=True):
    project_id: uuid.UUID = Field(foreign_key="project.id", primary_key=True)
    path: str = Field(primary_key=True)
    created: datetime = Field(default_factory=utcnow)
    user_id: uuid.UUID = Field(foreign_key="user.id")
    # Relationships
    project: Project = Relationship(back_populates="file_locks")
    user: User = Relationship()

    @computed_field
    @property
    def user_github_username(self) -> str | None:
        return self.user.github_username

    @computed_field
    @property
    def user_email(self) -> str:
        return self.user.email


class StorageUsage(BaseModel):
    limit_gb: float
    used_gb: float


class ItemLock(BaseModel):
    created: datetime
    user_id: uuid.UUID
    user_email: str
    user_github_username: str


class _ContentsItemBase(BaseModel):
    name: str
    path: str
    type: str | None
    size: int | None
    in_repo: bool
    content: str | None = None
    url: str | None = None
    calkit_object: dict | None = None
    lock: ItemLock | None = None
    storage: Literal["git", "dvc", "dvc-zip"] | None = None
    # Content hash of a DVC-tracked output. Two listings of the same path
    # at different refs are the same file exactly when this matches, which
    # size alone can't tell you.
    md5: str | None = None
    # Pipeline stage that produces this path, if any (from dvc.lock)
    stage: str | None = None


class ContentsItem(_ContentsItemBase):
    dir_items: list[_ContentsItemBase] | None = None
    # Full hash of the commit this was read at, so an importer can record
    # exactly what it got, even when it named a branch or nothing at all
    commit_sha: str | None = None


class PublicationOverleaf(BaseModel):
    project_id: str
    wdir: str | None = None
    url: str | None = None
    push_paths: list[str] = []
    sync_paths: list[str] = []
    last_sync_commit: str | None = None


class _DeclaredArtifact(BaseModel):
    """Base for an artifact read out of a hand-written calkit.yaml.

    Deliberately forgiving about what it reads: a missing title falls back
    to the file name, the older ``type`` spelling is read as ``kind``, and a
    kind outside the known set is dropped rather than refused, so one odd
    entry can't 500 a whole listing.
    """

    # What ``kind`` accepts; subclasses narrow the field itself to match
    _KINDS: ClassVar[tuple[str, ...]] = ()

    @model_validator(mode="before")
    @classmethod
    def _tolerate_declared_values(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        data = dict(data)
        # ``kind`` is what the CLI writes and what everything else in Calkit
        # calls this, but the hub itself wrote ``type`` until it was renamed,
        # so existing projects still have that spelling on disk.
        if not data.get("kind") and data.get("type"):
            data["kind"] = data["type"]
        if data.get("kind") not in cls._KINDS:
            data["kind"] = None
        if not data.get("title") and isinstance(data.get("path"), str):
            data["title"] = title_from_path(data["path"])
        return data


class Document(_DeclaredArtifact):
    """A document declared in calkit.yaml, not yet labeled a publication or
    presentation. Its format comes from its extension.
    """

    path: str
    title: str
    description: str | None = None
    stage: str | None = None
    # For a folder of documents, e.g., docs/, the ones in it
    files: list[str] | None = None
    # Found in the repo rather than declared, e.g., a docs/ folder
    detected: bool = False
    # What it's written in, from the stage that builds it, if it builds
    # one document
    source_path: str | None = None
    # The kind of that stage, e.g., myst, which says how it's written
    stage_kind: str | None = None
    # The Google Docs document it's kept the same as, if any
    google_doc_url: str | None = None


# The kinds a publication can be are the CLI's: it's what writes and reads
# calkit.yaml, and a kind it can't parse is one the project can't use. Note
# presentations and posters are presentations, not publications, so they're
# deliberately absent. Anything else declared is dropped rather than refused,
# per _DeclaredArtifact.
PublicationKind = CkPublicationKind


class PublicationLatexDiff(BaseModel):
    """A PDF marking up what changed in a publication between revisions."""

    from_ref: str
    to_ref: str
    path: str
    # The generated DVC stage that builds it
    stage: str | None = None
    content: str | None = None
    url: str | None = None
    storage: Literal["git", "dvc", "dvc-zip"] | None = None


class Publication(_DeclaredArtifact):
    """A publication declared in calkit.yaml."""

    _KINDS: ClassVar[tuple[str, ...]] = get_args(PublicationKind)
    path: str
    title: str
    description: str | None = None
    kind: PublicationKind | None = None
    stage: str | None = None
    stage_status: StageStatus | None = None
    content: str | None = None
    stage_info: DvcPipelineStage | None = None
    # The full Calkit pipeline stage definition from calkit.yaml, unlike
    # stage_info, which is the compiled DVC stage. A latex stage's target_path
    # identifies the source file to edit.
    calkit_stage: dict[str, Any] | None = None
    url: str | None = None
    overleaf: PublicationOverleaf | None = None
    storage: Literal["git", "dvc", "dvc-zip"] | None = None
    # From the diffs of the LaTeX stage that builds it
    latex_diffs: list[PublicationLatexDiff] = []
    # What it's written in, from the stage that builds it, if it builds
    # one document
    source_path: str | None = None


class PublicationComponent(BaseModel):
    """One file a publication is made of and where it comes from."""

    # Repo-relative
    path: str
    kind: Literal["produced", "authored", "attested", "imported", "unknown"]
    # In the publication's folder, read by its build stage from elsewhere
    # in the project, or included by a document with calkit.sty's commands
    via: Literal["folder", "input", "included"] = "folder"
    # For "produced": the stage that makes it, and that stage's kind, so a
    # map-paths copy can be told from something computed
    stage: str | None = None
    stage_kind: str | None = None
    # For "authored": where the source is edited
    source: Literal["overleaf", "git"] | None = None
    # For "unknown": a project figure with identical bytes, if any
    matching_figure: str | None = None
    size: int | None = None


class PublicationComponents(BaseModel):
    folder: str
    items: list[PublicationComponent]
    n_unknown: int


# More unsaved text than an editor sends, so a request can't tie the hub up
MAX_UNSAVED_FILES = 200
MAX_UNSAVED_CHARS = 8_000_000


def _check_unsaved_sources(sources: dict[str, str]) -> dict[str, str]:
    if len(sources) > MAX_UNSAVED_FILES or (
        sum(len(k) + len(v) for k, v in sources.items()) > MAX_UNSAVED_CHARS
    ):
        raise ValueError("Too much unsaved text")
    return sources


# Text that differs from what's committed, e.g., an editor's unsaved
# changes, by repo-relative path
UnsavedSources = Annotated[
    dict[str, str], AfterValidator(_check_unsaved_sources)
]


class LatexComponentsRequest(BaseModel):
    """A LaTeX document to bring calkit.sty's components in for."""

    # Repo-relative
    path: str
    # Text that differs from what's committed, e.g., an editor's unsaved
    # changes, by repo-relative path
    sources: UnsavedSources = {}


class LatexComponents(BaseModel):
    """What a document needs beside it for calkit.sty's commands, as
    ``calkit latex build`` would write it.
    """

    loads_calkit: bool
    # calkit.sty from this hub's Calkit, and _calkit/values.tex
    style: str | None = None
    values: str | None = None
    # Project paths to copy into _calkit, each at the same path under it
    copies: list[str] = []
    # Fragments of files, by the path to write each to under _calkit
    fragments: dict[str, str] = {}
    problems: list[str] = []


class QuartoComponentsRequest(BaseModel):
    """A Quarto document to bring Calkit's extension and components in
    for."""

    # Repo-relative
    path: str
    # Text that differs from what's committed, e.g., an editor's unsaved
    # changes, by repo-relative path
    sources: UnsavedSources = {}


class QuartoComponents(BaseModel):
    """What rendering a Quarto document elsewhere needs for Calkit's
    shortcodes and components, as ``calkit quarto render`` would write it.
    """

    # Files written for it, by project path: the extension from this hub's
    # Calkit, and the values it quotes from references
    extension: dict[str, str] = {}
    # Project files its values and components read when it renders, for
    # the caller to fetch
    files: list[str] = []
    # Where its components and values came from, and where the extension
    # reads that, relative to the project
    provenance_path: str | None = None
    provenance: dict[str, Any] | None = None
    problems: list[str] = []


class TypstComponentsRequest(BaseModel):
    path: str
    # Unsaved text, by project path, read instead of what's committed
    sources: UnsavedSources = {}


class TypstComponents(BaseModel):
    """What compiling a Typst document elsewhere needs for Calkit's
    library, as the pipeline would write it."""

    # Files written for it, by project path: Calkit's library from this
    # hub's Calkit, and the values it quotes from references
    written: dict[str, str] = {}
    # Project files it reads, for the caller to fetch
    files: list[str] = []
    # Files it reads that the project doesn't have yet, e.g., a figure the
    # pipeline hasn't made, which Typst stops at, so the caller can stand in
    # for them
    missing: list[str] = []
    provenance: dict[str, Any] | None = None
    problems: list[str] = []


class MystComponentsRequest(BaseModel):
    path: str
    # Unsaved text, by project path, read instead of what's committed
    sources: UnsavedSources = {}


class MystComponents(BaseModel):
    """What rendering a MyST document elsewhere needs for Calkit's roles and
    directives, as ``calkit myst build`` would write it."""

    # The plugin from this hub's Calkit, by project path
    plugin: dict[str, str] = {}
    # Project files it reads when it renders, for the caller to fetch
    files: list[str] = []
    # Where its components and values came from, with each value's text,
    # and where the plugin reads that, relative to the project
    provenance_path: str | None = None
    provenance: dict[str, Any] | None = None
    problems: list[str] = []


class MiscArtifact(BaseModel):
    """A calkit.yaml ``misc`` entry: a path attributed to someone or to
    somewhere, without being a figure, dataset, or publication.
    """

    path: str
    title: str | None = None
    description: str | None = None
    created_by: list[dict[str, Any]] | None = None
    imported_from: dict[str, Any] | None = None

    @field_validator("created_by", mode="before")
    @classmethod
    def get_creator_list(cls, value: Any) -> Any:
        # calkit.yaml writes a single creator as one person, not a list
        return [value] if isinstance(value, dict) else value


# Question evidence models live here (after Figure, Result, and Publication) so
# their resolved-artifact fields reference already-defined types.
EvidenceKind = Literal[
    "figure", "result", "value", "table", "publication", "document"
]


class QuestionEvidenceValue(SQLModel):
    """One of the named values a result evidence entry cites."""

    name: str
    key: str
    # Read from the result file, like QuestionEvidence.value
    value: str | None = None


class QuestionEvidence(SQLModel):
    # None for a plain file cited by path, e.g., a log or a script
    kind: EvidenceKind | None
    path: str
    key: str | None = None
    # For result evidence citing several values in its file, each by name,
    # shown together on one card
    values: list[QuestionEvidenceValue] | None = None
    # What a value is called in the question's templates
    name: str | None = None
    # Where in a publication or document the evidence is, for the reader
    section: str | None = None
    # A publication's source anchor, e.g., a LaTeX label
    label: str | None = None
    # The lines a plain file is cited at, e.g., "8" or "8-12"
    lines: str | None = None
    # Why this piece of evidence answers the question. Written inline in
    # calkit.yaml, or kept in a file and cited by path -- a paragraph of
    # reasoning belongs in a file the pipeline can rebuild, not in a YAML
    # string nobody can diff. Either way this is the text to show.
    explanation: str | None = None
    # The file the explanation was read from, when it came from one. Lets
    # the page link to it, and say how to render it: a .md explanation is
    # a document, not a YAML scalar that happens to contain markdown.
    explanation_path: str | None = None
    # The ref the evidence itself names, if any: evidence can cite a branch,
    # tag, or commit other than the one being browsed, e.g. an answer backed
    # by the figure as it stood when the answer was written. Carried through
    # unresolved, since it's what links to the artifact have to point at.
    git_ref: str | None = None
    # Resolved artifact the evidence points to, if it could be found
    figure: Figure | None = None
    result: Result | None = None
    publication: Publication | None = None
    # For result evidence with a key, the value read from the result file so it
    # can be shown dashboard-style
    value: str | None = None
    # The pipeline stage that produces the cited path, and its status, both
    # resolved at the evidence's own ref. Evidence whose stage is stale is
    # citing an artifact the pipeline would rebuild differently, which is
    # worth knowing before trusting it as an answer.
    stage: str | None = None
    stage_status: StageStatus | None = None
    # Why this citation shouldn't be taken at face value, if it shouldn't.
    # 'missing': it resolves to nothing -- never pushed, deleted, or at a ref
    # that isn't there. 'pipeline': the stage that made it is out of date.
    # 'frozen': the stage is frozen, or downstream of one that is, so the
    # pipeline will never call it stale however far its inputs have moved --
    # and the citation doesn't name a Git ref that would pin what it refers
    # to.
    stale_reason: Literal["missing", "pipeline", "frozen"] | None = None


class QuestionEvidencePost(SQLModel):
    # None for a plain file, which is written without a kind
    kind: EvidenceKind | None
    path: str
    key: str | None = None
    # Name to key, for result evidence citing several values
    values: dict[str, str] | None = None
    name: str | None = None
    section: str | None = None
    label: str | None = None
    lines: str | None = None
    explanation: str | None = None
    # Set instead of ``explanation`` to point at a file holding it. The two
    # are alternatives: a path wins, since the file is the record and the
    # text the reader saw was only a copy of it.
    explanation_path: str | None = None
    git_ref: str | None = None


class QuestionSignOff(SQLModel):
    """A verification or validation of a question, checked against history.

    A verification says the stages behind the evidence implement the
    approach; a validation says the approach suits the question and the
    evidence justifies the answer. Stale means what it vouches for changed
    after the commit that added it; unchecked means that commit couldn't be
    found.
    """

    # Their name, or their email if no name is given
    by: str
    date: str | None = None
    notes: str | None = None
    with_ai: list[str] = []
    status: Literal["current", "stale", "unchecked"]
    # What changed, when stale
    message: str | None = None


class QuestionPublic(SQLModel):
    id: uuid.UUID
    project_id: uuid.UUID
    number: int
    question: str
    hypothesis: str | None = None
    approach: str | None = None
    answer: str | None = None
    evidence: list[QuestionEvidence] = []
    verifications: list[QuestionSignOff] = []
    validations: list[QuestionSignOff] = []


class QuestionPut(SQLModel):
    question: str | None = None
    hypothesis: str | None = None
    # Left as is when not sent, so an older client can't clear it
    approach: str | None = None
    answer: str | None = None
    evidence: list[QuestionEvidencePost] = []


# Like PublicationKind, the CLI's list is the one that counts: it's strict
# about presentation kinds, so a kind only the hub knows makes it refuse the
# whole calkit.yaml.
PresentationKind = CkPresentationKind


class ArtifactComponent(BaseModel):
    """A project figure, value, or table shown in an artifact, e.g., a
    Google Slides presentation, as its export recorded it.
    """

    kind: Literal["figure", "value", "table"]
    path: str
    key: str | None = None
    format: str | None = None
    # Where it is, e.g., the slide it's on
    slide_id: str | None = None


class Presentation(_DeclaredArtifact):
    """A presentation declared in calkit.yaml, or auto-detected in the repo."""

    _KINDS: ClassVar[tuple[str, ...]] = get_args(PresentationKind)
    path: str
    title: str
    description: str | None = None
    kind: PresentationKind | None = None
    stage: str | None = None
    content: str | None = None
    stage_info: DvcPipelineStage | None = None
    # Its stage as calkit.yaml declares it, and whether it's out of date
    calkit_stage: dict | None = None
    stage_status: StageStatus | None = None
    url: str | None = None
    storage: Literal["git", "dvc", "dvc-zip"] | None = None
    # Where it's edited, when that's somewhere else, e.g., Google Slides
    edit_url: str | None = None
    # The project figures, values, and tables it shows
    components: list[ArtifactComponent] = []
    # What it's written in, from the stage that builds it, if it builds
    # one document
    source_path: str | None = None


class GoogleFile(BaseModel):
    id: str
    title: str | None
    # E.g., "presentation" or "drawing"
    kind: str
    url: str
    modified_time: str


class GoogleFigurePut(BaseModel):
    replaced: int
    added: bool
    modified_time: str


class GoogleSlide(BaseModel):
    id: str
    notes: str
    notes_id: str | None
    is_skipped: bool
    bounds: list[float] | None


class GoogleSlides(BaseModel):
    page_size: list[float]
    slides: list[GoogleSlide]


class GoogleSlideTagsPost(BaseModel):
    tags: dict[str, str]


class GoogleSlideTagsResponse(BaseModel):
    tagged: int


GoogleComponentKind = Literal["figure", "table", "value", "values", "result"]


class GoogleComponent(BaseModel):
    """A project component a presentation shows, found by its alt text
    title, with its name and project as the link gives them, since the hub
    doesn't look them up.
    """

    kind: GoogleComponentKind
    path: str
    name: str | None = None
    key: str | None = None
    format: str | None = None
    project: str | None = None
    slide_id: str
    element_id: str
    tag: str
    # What a value's text box, or each of a table's cells, says now
    text: str | None = None
    rows: list[list[str]] | None = None


class GoogleDocument(BaseModel):
    """A Google Docs document's content, as the Docs API gives it."""

    revision_id: str | None = None
    n_tabs: int
    body: dict[str, Any]
    # How wide its text is, and each image's width and height, by ID, in
    # points
    text_width: float = 0
    image_sizes: dict[str, list[float]] = {}


class GoogleDocumentReply(BaseModel):
    author: str
    created: str
    text: str


class GoogleDocumentComment(GoogleDocumentReply):
    """A comment thread on a Google Docs document."""

    id: str
    resolved: bool
    # By email
    assignee: str | None = None
    # What it's on, or was
    quoted: str | None = None
    replies: list[GoogleDocumentReply] = []


class GoogleDocumentEditsPost(BaseModel):
    # Docs API requests, which are refused if the document has been edited
    # since the revision
    requests: list[dict[str, Any]]
    revision_id: str
    # The images they put in the document, in base64, by the path requests
    # have in place of a URL
    images: dict[str, str] = {}


class GoogleComponentsPut(BaseModel):
    # Text by tag, for values, and rows by tag, for tables
    values: dict[str, str] = {}
    tables: dict[str, list[list[str]]] = {}


class GoogleComponentsPutResponse(BaseModel):
    values: int
    tables: int
    modified_time: str


class Notebook(BaseModel):
    path: str
    title: str | None = None
    description: str | None = None
    stage: str | None = None
    # 'source' is the notebook's own code, which is what there is to show for
    # a marimo notebook: it's a Python module, and what running it produces
    # is an app rather than an executed copy of itself.
    output_format: Literal["html", "notebook", "source"] | None = None
    url: str | None = None
    content: str | None = None
    storage: Literal["git", "dvc", "dvc-zip"] | None = None
    # Key in the project's ``apps`` mapping, when this notebook's stage is
    # what builds that app
    app: str | None = None


class FeatureVote(SQLModel, table=True):
    """A single user's vote for a not-yet-built feature.

    Used to gauge demand for features we haven't committed to building (e.g.,
    creating external releases from within Calkit rather than the CLI). One row
    per user per ``feature`` -- the unique constraint makes voting idempotent.
    """

    __table_args__ = (
        sqlalchemy.UniqueConstraint(
            "user_id", "feature", name="featurevote_user_id_feature_key"
        ),
    )
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="user.id")
    feature: str = Field(index=True, max_length=64)
    created: datetime = Field(default_factory=utcnow)


class FeatureVoteStatus(SQLModel):
    """Vote tally for a feature plus whether the current user has voted."""

    feature: str
    count: int
    has_voted: bool


class FeatureVoter(SQLModel):
    email: str
    full_name: str | None = None
    account_name: str | None = None
    created: datetime


class FeatureVoteSummary(SQLModel):
    """Every vote for one feature, for the admin page: demand is only
    useful alongside who's asking, which is what feedback shows too."""

    feature: str
    count: int
    voters: list[FeatureVoter]


class GitRef(BaseModel):
    """Represents a Git reference (commit, tag, or branch)."""

    name: str  # Full ref name (e.g., "main", "v1.0.0", "abc123def456...")
    kind: Literal["branch", "tag", "commit"]  # Kind of ref
    message: str | None = None  # Commit/tag message
    author: str | None = None  # Commit author
    timestamp: str | None = None  # ISO format datetime
    hash: str | None = None  # Full commit hash
    short_hash: str | None = (
        None  # Short commit hash (7 chars); consumer may truncate hash if needed
    )
    is_default: bool = False  # Whether this is the default branch
    ahead: int = 0  # Commits ahead of default branch
    behind: int = 0  # Commits behind default branch

"""Functionality for working with users."""

import base64
import hmac
import json
import logging
import secrets
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Iterator, NoReturn

import requests
from fastapi import HTTPException, Response
from requests.exceptions import JSONDecodeError
from sqlmodel import Session, col, func, select

import app.github
import app.stripe
import calkit.google
import calkit.invenio
import calkit.presentations
import calkit.releases
from app import utcnow
from app.config import settings
from app.core import (
    ACCOUNT_NAME_RULE,
    INVALID_ACCOUNT_NAMES,
    ORG_ONLY_ACCOUNT_NAMES,
    account_name_is_valid,
    sanitize_account_name,
)
from app.github import token_resp_text_to_dict
from app.messaging import (
    EMAIL_VERIFICATION_CODE_MINUTES,
    generate_confirm_email_change_email,
    generate_confirm_two_factor_email,
    generate_email_changed_email,
    generate_two_factor_locked_email,
    send_email,
)
from app.models import (
    Account,
    DeviceAuth,
    GoogleDocumentEditsPost,
    RefreshToken,
    User,
    UserCreate,
    UserDailyCount,
    UserEmailVerification,
    UserExternalCredential,
    UserGitHubToken,
    UserSubscription,
    UserTOTP,
    UserUpdate,
)
from app.security import (
    create_second_factor_token as security_create_second_factor_token,
)
from app.security import (
    decode_second_factor_token,
    decrypt_secret,
    encrypt_secret,
    generate_email_verification_token,
    generate_totp_secret,
    get_password_hash,
    match_totp_step,
    verify_email_verification_token,
    verify_password,
)
from calkit.overleaf import WebClient

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def get_external_credential(
    session: Session,
    user: User,
    provider: str,
    label: str = "default",
) -> UserExternalCredential | None:
    statement = select(UserExternalCredential).where(
        UserExternalCredential.user_id == user.id,
        UserExternalCredential.provider == provider,
        UserExternalCredential.label == label,
    )
    return session.exec(statement).first()


def get_external_secret_payload(
    session: Session,
    user: User,
    provider: str,
    label: str = "default",
) -> str:
    credential = get_external_credential(
        session=session,
        user=user,
        provider=provider,
        label=label,
    )
    if credential is None:
        raise HTTPException(404, f"No {provider} credential found")
    return decrypt_secret(credential.secret_payload)


def save_external_credential(
    session: Session,
    user: User,
    provider: str,
    secret_payload: str,
    *,
    credential_type: str = "oauth2",
    label: str = "default",
    scopes: str | None = None,
    provider_account_id: str | None = None,
    metadata_json: dict[str, Any] | None = None,
    expires: datetime | None = None,
    refresh_token_expires: datetime | None = None,
) -> UserExternalCredential:
    now = utcnow()
    credential = get_external_credential(
        session=session,
        user=user,
        provider=provider,
        label=label,
    )
    if credential is None:
        credential = UserExternalCredential(
            user_id=user.id,
            provider=provider,
            credential_type=credential_type,
            label=label,
            secret_payload=encrypt_secret(secret_payload),
            scopes=scopes,
            provider_account_id=provider_account_id,
            metadata_json=metadata_json,
            expires=expires,
            refresh_token_expires=refresh_token_expires,
        )
    else:
        credential.credential_type = credential_type
        credential.secret_payload = encrypt_secret(secret_payload)
        credential.scopes = scopes
        credential.provider_account_id = provider_account_id
        credential.metadata_json = metadata_json
        credential.expires = expires
        credential.refresh_token_expires = refresh_token_expires
        credential.updated = now
    session.add(credential)
    session.commit()
    session.refresh(credential)
    return credential


def check_email_allowed(email: str | None) -> None:
    """Refuse an email the hub's allowlist doesn't cover.

    Enforced at every point where an identity enters or re-enters the
    system, so a private instance can't be signed up for or logged into
    by someone left off the list.
    """
    if not settings.email_allowed(email):
        logger.info(f"Email not allowed on this hub: {email}")
        raise HTTPException(
            403, "This Calkit hub is not open to this email address"
        )


def create_user(*, session: Session, user_create: UserCreate) -> User:
    check_email_allowed(user_create.email)
    # A name they typed is checked; one derived from a GitHub handle or an
    # email address is cleaned up, since they never chose it and an address
    # like "a.b+c@x.com" would otherwise be refused a signup.
    # The name as typed is kept for display; the account itself is named by
    # the normalized form.
    display_name = user_create.account_name
    if user_create.account_name:
        account_name = user_create.account_name.lower()
        if not account_name_is_valid(account_name):
            raise HTTPException(422, ACCOUNT_NAME_RULE)
    else:
        account_name = sanitize_account_name(
            user_create.github_username or user_create.email.split("@")[0]
        )
        if not account_name_is_valid(account_name):
            # Nothing usable was left, so give them something that works;
            # they can rename later.
            account_name = f"user-{secrets.token_hex(4)}"
        display_name = account_name
    # Only set a GitHub name when the user actually has a GitHub account;
    # GitHub-less (email/Google) signups leave it null.
    github_name = user_create.github_username
    if account_name in (INVALID_ACCOUNT_NAMES + ORG_ONLY_ACCOUNT_NAMES):
        raise HTTPException(422, "Invalid account name")
    existing = session.exec(
        select(Account).where(Account.name == account_name.lower())
    ).first()
    if existing is not None and user_create.account_name:
        raise HTTPException(422, "Account name is already taken")
    if existing is not None:
        # A name nobody chose (the email's local part, or a GitHub name
        # already used here) shouldn't block signup: a second alex@ gets
        # alex-2
        base = account_name
        for n in range(2, 1000):
            account_name = f"{base}-{n}"
            if (
                session.exec(
                    select(Account).where(Account.name == account_name.lower())
                ).first()
                is None
            ):
                break
        else:
            raise HTTPException(422, "Account name is already taken")
    user = User.model_validate(
        user_create,
        update={
            "hashed_password": get_password_hash(user_create.password),
            "account": Account(
                name=account_name,
                display_name=display_name or account_name,
                github_name=github_name,
            ),  # type: ignore
        },
    )
    # Give the user a free subscription by default
    user.subscription = UserSubscription(
        period_months=1,
        plan_id=0,
        price=0.0,
    )  # type: ignore
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def update_user(
    *, session: Session, db_user: User, user_in: UserUpdate
) -> Any:
    user_data = user_in.model_dump(exclude_unset=True)
    extra_data = {}
    if "password" in user_data:
        password = user_data["password"]
        hashed_password = get_password_hash(password)
        extra_data["hashed_password"] = hashed_password
    # Deactivating a user signs them out everywhere
    if user_data.get("is_active") is False:
        end_sign_in_sessions(session=session, user=db_user)
    db_user.sqlmodel_update(user_data, update=extra_data)
    session.add(db_user)
    session.commit()
    session.refresh(db_user)
    return db_user


def get_user_by_email(*, session: Session, email: str) -> User | None:
    """Get a user by email, ignoring case, preferring an exact match, since
    older accounts may differ only in case.
    """
    statement = (
        select(User)
        .where(func.lower(User.email) == email.lower())
        .order_by(col(User.email) != email)
    )
    session_user = session.exec(statement).first()
    return session_user


def email_is_verified(*, session: Session, user: User) -> bool:
    """Whether the account's email is known to belong to whoever holds it.

    See ``User.email_verified`` for what counts.
    """
    return user.email_verified


EMAIL_VERIFICATION_RESEND_SECONDS = 60
EMAIL_VERIFICATION_MAX_ATTEMPTS = 5
# Across every emailed code, i.e., for verifying an address, changing it, or
# setting up two-factor authentication, so guessing can't go on by asking
# for new codes
EMAILED_CODES_PER_DAY = 10
WRONG_EMAILED_CODES_PER_DAY = 20


def get_daily_count(
    session: Session, user: User, kind: str, limit: int, detail: str
) -> UserDailyCount:
    """Today's count of something limited per day for the user, locked for
    updating, refusing with a 429 once it has reached the limit.
    """
    from sqlalchemy.dialects.postgresql import insert

    today = utcnow().date()
    session.exec(
        insert(UserDailyCount)
        .values(user_id=user.id, kind=kind, day=today, count=0)
        .on_conflict_do_nothing()
    )
    row = session.exec(
        select(UserDailyCount)
        .where(UserDailyCount.user_id == user.id)
        .where(UserDailyCount.kind == kind)
        .with_for_update()
    ).one()
    if row.day != today:
        row.day = today
        row.count = 0
    if row.count >= limit:
        session.commit()
        raise HTTPException(429, detail)
    return row


def count_wrong_emailed_code(session: Session, user: User) -> UserDailyCount:
    """Today's count of wrong emailed codes, which the caller adds to if
    another one is wrong.
    """
    return get_daily_count(
        session,
        user,
        "wrong-emailed-codes",
        WRONG_EMAILED_CODES_PER_DAY,
        "Too many wrong codes today; try again tomorrow",
    )


def count_emailed_code(session: Session, user: User) -> None:
    """Count a code about to be emailed, refusing past the daily limit."""
    row = get_daily_count(
        session,
        user,
        "emailed-codes",
        EMAILED_CODES_PER_DAY,
        "Too many codes sent today; try again tomorrow",
    )
    row.count += 1
    session.add(row)


def hash_email_verification_code(code: str, email: str | None = None) -> str:
    """The stored form of a code: an HMAC under the server's secret.

    Six digits is too small a space to protect with a slow hash alone,
    which is why guesses are counted; keying the hash keeps a leaked table
    from being useful on its own. An emailed code is bound to the address
    it proves: the current one for verifying, or the new one for changing
    it, so it can't vouch for any other.
    """
    message = code if email is None else f"{code}\n{email.lower()}"
    return hmac.new(
        settings.SECRET_KEY.encode(), message.encode(), "sha256"
    ).hexdigest()


def create_email_verification(
    *, session: Session, user: User, new_email: str | None = None
) -> tuple[str, str]:
    """Issue a fresh code and link token for the user's current email.

    Returns the code and the token, which the caller emails. Any earlier
    code stops working. Raises 429 when one was sent less than a minute
    ago, so the endpoint can't be used to flood an inbox, or when too many
    were sent today.
    """
    now = utcnow()
    existing = user.email_verification
    if (
        existing is not None
        and (now - existing.created).total_seconds()
        < EMAIL_VERIFICATION_RESEND_SECONDS
    ):
        raise HTTPException(
            429, "A code was just sent. Wait a minute before asking again."
        )
    count_emailed_code(session, user)
    code = f"{secrets.randbelow(10**6):06d}"
    expires = now + timedelta(minutes=EMAIL_VERIFICATION_CODE_MINUTES)
    code_hash = hash_email_verification_code(code, new_email or user.email)
    if existing is None:
        existing = UserEmailVerification(
            user_id=user.id, code_hash=code_hash, expires=expires
        )
    else:
        existing.code_hash = code_hash
        existing.created = now
        existing.expires = expires
        existing.attempts = 0
    session.add(existing)
    session.commit()
    session.refresh(user)
    token = generate_email_verification_token(
        user_id=user.id, email=user.email
    )
    return code, token


def apply_analytics_consent(
    *, session: Session, user: User, consent: bool | None
) -> User:
    """Save a consent answer sent with a signup or login, if the account
    has none yet.
    """
    if consent is not None and user.analytics_consent is None:
        user.analytics_consent = consent
        session.add(user)
        session.commit()
        session.refresh(user)
    return user


def mark_email_verified(*, session: Session, user: User) -> User:
    """Record that the user's current email is theirs, once."""
    if user.email_verified_at is None:
        user.email_verified_at = utcnow()
        session.add(user)
    if user.email_verification is not None:
        session.delete(user.email_verification)
    session.commit()
    session.refresh(user)
    return user


def check_email_verification_code(
    *, session: Session, user: User, code: str, new_email: str | None = None
) -> None:
    """Check a code emailed to the user's current address, using it up.

    A wrong code counts as an attempt; past the limit the code stops
    working and a new one has to be requested, and wrong codes are limited
    per day too, which is what keeps guessing all million of them from
    being an option. The code is kept until it's used, so asking for
    another is still limited to once a minute.
    """
    pending = user.email_verification
    if pending is None:
        raise HTTPException(400, "No verification code has been sent")
    # Locked, so parallel guesses can't all get in under the limit
    session.refresh(pending, with_for_update=True)
    if pending.attempts >= EMAIL_VERIFICATION_MAX_ATTEMPTS:
        raise HTTPException(400, "Too many wrong codes; request a new one")
    if pending.expires < utcnow():
        raise HTTPException(400, "That code has expired; request a new one")
    wrong_today = count_wrong_emailed_code(session, user)
    if not hmac.compare_digest(
        pending.code_hash,
        hash_email_verification_code(code.strip(), new_email or user.email),
    ):
        pending.attempts += 1
        wrong_today.count += 1
        session.add(pending)
        session.add(wrong_today)
        session.commit()
        if pending.attempts >= EMAIL_VERIFICATION_MAX_ATTEMPTS:
            raise HTTPException(400, "Too many wrong codes; request a new one")
        raise HTTPException(400, "That code isn't right")
    session.delete(pending)
    # So saving the user later doesn't try to save the deleted code too
    session.flush()
    session.expire(user, ["email_verification"])


def confirm_email_verification_code(
    *, session: Session, user: User, code: str
) -> User:
    """Check an entered code and, if it's right, mark the email verified."""
    check_email_verification_code(session=session, user=user, code=code)
    return mark_email_verified(session=session, user=user)


def send_email_change_code(
    *, session: Session, user: User, new_email: str
) -> None:
    """Email a code to the user's current address for changing it.

    Whoever holds a session could otherwise move the account to an address
    they control, and with it everything that's proven by email, e.g.,
    setting up a second factor or resetting the password.
    """
    if not user.email_verified:
        raise HTTPException(400, "An unverified email can be changed as is")
    code, _ = create_email_verification(
        session=session, user=user, new_email=new_email
    )
    email_data = generate_confirm_email_change_email(
        email_to=user.email, new_email=new_email, code=code
    )
    send_email(
        email_to=user.email,
        subject=email_data.subject,
        html_content=email_data.html_content,
    )


def change_email(
    *,
    session: Session,
    user: User,
    new_email: str,
    code: str | None,
    keep_session: uuid.UUID,
) -> None:
    """Change the user's email, which takes a code sent to the current one
    for this new address if it's verified.

    The new address isn't verified until the user proves it is. The old one
    hears about it, and every other sign-in ends.
    """
    old_email = user.email
    was_verified = user.email_verified
    if was_verified:
        if not code:
            raise HTTPException(
                403, "Changing a verified email takes a code sent to it"
            )
        check_email_verification_code(
            session=session, user=user, code=code, new_email=new_email
        )
    user.email = new_email
    user.email_verified_at = None
    session.add(user)
    end_sign_in_sessions(session=session, user=user, keep=keep_session)
    if was_verified and settings.emails_enabled:
        email_data = generate_email_changed_email(
            email_to=old_email, new_email=new_email
        )
        send_email(
            email_to=old_email,
            subject=email_data.subject,
            html_content=email_data.html_content,
        )


def end_sign_in_sessions(
    *, session: Session, user: User, keep: uuid.UUID | None = None
) -> None:
    """Sign the user out everywhere, except the session to keep, e.g.,
    after their password changes.

    Access tokens are short-lived, and anything sensitive also checks that
    its session is still live, so this takes effect right away there.
    """
    tokens = session.exec(
        select(RefreshToken)
        .where(RefreshToken.user_id == user.id)
        .where(RefreshToken.is_active)
    ).all()
    for token in tokens:
        if keep is None or token.session_id != keep:
            token.is_active = False
            session.add(token)
    forget_device_authorizations(session=session, user_id=user.id)


def forget_device_authorizations(
    *, session: Session, user_id: uuid.UUID
) -> None:
    """Drop CLI logins the user authorized but no CLI has picked up yet,
    since the session ending may be the one that authorized them, which
    isn't recorded.
    """
    pending = session.exec(
        select(DeviceAuth).where(DeviceAuth.user_id == user_id)
    ).all()
    for auth_request in pending:
        session.delete(auth_request)


def end_sign_in_session(
    *, session: Session, user_id: uuid.UUID, session_id: uuid.UUID
) -> None:
    """Sign out one sign-in, e.g., when its owner signs out."""
    tokens = session.exec(
        select(RefreshToken)
        .where(RefreshToken.user_id == user_id)
        .where(RefreshToken.session_id == session_id)
        .where(RefreshToken.is_active)
    ).all()
    for token in tokens:
        token.is_active = False
        session.add(token)
    forget_device_authorizations(session=session, user_id=user_id)


def confirm_email_verification_token(*, session: Session, token: str) -> User:
    """Mark an email verified from the link in the message, without login.

    The token names the user and the address it was sent to; an address
    changed since then leaves the old link proving nothing about the new
    one, so the two have to still match.
    """
    claims = verify_email_verification_token(token)
    if claims is None:
        raise HTTPException(400, "This link is invalid or has expired")
    user_id, email = claims
    user = session.get(User, user_id)
    if user is None or user.email.lower() != email.lower():
        raise HTTPException(400, "This link is invalid or has expired")
    if not user.is_active:
        raise HTTPException(400, "Inactive user")
    return mark_email_verified(session=session, user=user)


def link_github_account(
    *,
    session: Session,
    user: User,
    github_username: str,
    github_id: int | None = None,
) -> None:
    """Attach a GitHub identity to an account.

    Only the GitHub name and ID change: account names are immutable, since
    every project URL, configured DVC remote, and object storage path is
    keyed by them.
    """
    user.account.github_name = github_username
    user.account.github_id = github_id
    session.add(user.account)
    session.commit()
    session.refresh(user)


def get_github_id(*, session: Session, user: User) -> int | None:
    """The ID of the GitHub account a user has linked, or None if it isn't
    known, saving it if it's only now been found from their GitHub token.
    """
    if user.account.github_id is None and user.account.github_name is not None:
        try:
            token = get_github_token(session=session, user=user)
            resp = requests.get(
                "https://api.github.com/user",
                headers={"Authorization": f"Bearer {token}"},
                timeout=10,
            )
        except (HTTPException, requests.RequestException) as e:
            logger.info(f"Couldn't get GitHub ID of user {user.id}: {e}")
            return None
        if resp.status_code == 200:
            github_id: int | None = resp.json().get("id")
            # Someone with two accounts here can have linked both to it
            if not _github_id_taken(session, github_id):
                user.account.github_id = github_id
                session.add(user.account)
                session.commit()
            return github_id
    return user.account.github_id


def _github_id_taken(session: Session, github_id: int | None) -> bool:
    return (
        session.exec(
            select(Account.id).where(Account.github_id == github_id)
        ).first()
        is not None
    )


def save_github_id_from_username(
    *, session: Session, account: Account, token: str | None = None
) -> bool:
    """Save the ID of the GitHub account that has an account's GitHub
    username, unless it's newer than the account here, since it's then not
    the one that was linked.
    """
    resp = requests.get(
        f"https://api.github.com/users/{account.github_name}",
        headers={"Authorization": f"Bearer {token}"} if token else {},
        timeout=10,
    )
    if resp.status_code != 200:
        return False
    info = resp.json()
    if not app.github.made_before(info, account.created) or _github_id_taken(
        session, info["id"]
    ):
        return False
    account.github_id = info["id"]
    session.add(account)
    session.commit()
    return True


def refresh_github_username(
    *, session: Session, user: User, access_token: str | None = None
) -> None:
    """Update the GitHub username of a user whose old one is now someone
    else's.
    """
    try:
        resp = requests.get(
            f"https://api.github.com/user/{user.account.github_id}",
            headers=(
                {"Authorization": f"Bearer {access_token}"}
                if access_token
                else {}
            ),
            timeout=10,
        )
        login = resp.json().get("login") if resp.status_code == 200 else None
    except requests.RequestException:
        login = None
    if login is None or login == user.account.github_name:
        raise HTTPException(
            409, "GitHub username in use by another Calkit account"
        )
    user.account.github_name = login
    session.add(user.account)
    session.commit()


def get_user_by_github_account(
    *,
    session: Session,
    github_id: int,
    github_username: str,
    access_token: str | None = None,
) -> User | None:
    """Get the user a GitHub account belongs to, by its ID, since usernames
    can change hands, bringing their username up to date.

    For one linked before IDs were saved, that's confirmed with the token
    they linked it with, or the emails ``access_token`` can see.
    """
    holder = get_user_by_github_username(
        session=session, github_username=github_username
    )
    user = session.exec(
        select(User).join(Account).where(Account.github_id == github_id)
    ).first()
    if user is None and holder is not None:
        known_id = get_github_id(session=session, user=holder)
        if (
            known_id is None
            and access_token is not None
            and holder.email_verified
            and app.github.has_verified_email(access_token, holder.email)
        ):
            known_id = github_id
        if known_id is None:
            raise HTTPException(
                400,
                "Can't confirm GitHub account; "
                + (
                    "sign in to Calkit with GitHub, then try again"
                    if access_token is None
                    else "sign in with email, then reconnect GitHub in "
                    "settings"
                ),
            )
        if known_id == github_id:
            user = holder
        else:
            refresh_github_username(
                session=session, user=holder, access_token=access_token
            )
    elif user is not None and holder is not None and holder.id != user.id:
        # Nothing is known of a holder without an ID except that it isn't
        # them, so that doesn't stop this user from having their username
        if get_github_id(session=session, user=holder) not in (
            None,
            github_id,
        ):
            refresh_github_username(
                session=session, user=holder, access_token=access_token
            )
    if user is not None and (
        user.account.github_name != github_username
        or user.account.github_id != github_id
    ):
        link_github_account(
            session=session,
            user=user,
            github_username=github_username,
            github_id=github_id,
        )
    return user


def get_user_by_github_username(
    *, session: Session, github_username: str
) -> User | None:
    """Get a user by their GitHub username."""
    statement = (
        select(User)
        .join(Account)
        .where(Account.github_name == github_username)
        # One with an ID is known to have it, if there's another that did
        .order_by(col(Account.github_id).is_(None))
    )
    session_user = session.exec(statement).first()
    return session_user


def authenticate(
    *, session: Session, email: str, password: str
) -> User | None:
    db_user = get_user_by_email(session=session, email=email)
    if not db_user:
        return None
    if not verify_password(password, db_user.hashed_password):
        return None
    return db_user


def get_github_token(session: Session, user: User) -> str:
    """Get a user's decrypted GitHub access token, automatically refreshing if
    necessary. Tries new UserExternalCredential table first, falls back to
    legacy UserGitHubToken.
    """

    def load_credential(lock: bool) -> UserExternalCredential | None:
        query = select(UserExternalCredential).where(
            UserExternalCredential.user_id == user.id,
            UserExternalCredential.provider == "github",
            UserExternalCredential.label == "default",
        )
        if lock:
            query = query.with_for_update()
        return session.exec(query).first()

    def refresh_due(credential: UserExternalCredential) -> bool:
        return (
            credential.expires is not None
            and (utcnow() + timedelta(minutes=30)) >= credential.expires
        )

    # Fast path: a plain read, deliberately not SELECT ... FOR UPDATE. That
    # lock is held until the request's session closes, and `get_repo` asks for
    # this token on every project read, so taking it here made every
    # concurrent request for this user queue behind whichever one was doing
    # the slowest Git/object-storage work -- a whole page's worth of requests
    # serializing on one row. Only the branches that write it need the lock.
    credential = load_credential(lock=False)
    if credential is not None and not refresh_due(credential):
        tokens = json.loads(decrypt_secret(credential.secret_payload))
        return tokens["access_token"]
    # Slow path: we're about to write, so re-read under the row lock and
    # re-check. Whoever held the lock ahead of us may have refreshed already,
    # and refreshing a second time would invalidate the token they just
    # stored. Expire first so the locked read repopulates the instance rather
    # than handing back the copy the identity map already holds.
    if credential is not None:
        session.expire(credential)
    credential = load_credential(lock=True)
    if credential is not None and not refresh_due(credential):
        tokens = json.loads(decrypt_secret(credential.secret_payload))
        return tokens["access_token"]
    # Fall back to legacy table if not in new system
    if credential is None:
        logger.info(
            f"No UserExternalCredential for {user.email}, checking legacy table"
        )
        legacy_query = (
            select(UserGitHubToken)
            .where(UserGitHubToken.user_id == user.id)
            .with_for_update()
        )
        legacy_token = session.exec(legacy_query).first()
        if legacy_token is None:
            logger.info(f"{user.email} has no GitHub token")
            raise HTTPException(401, "User needs to authenticate with GitHub")
        # Migrate from legacy to new system
        logger.info(
            f"Migrating {user.email} GitHub token to new credential system"
        )
        payload = json.dumps(
            {
                "access_token": decrypt_secret(legacy_token.access_token),
                "refresh_token": decrypt_secret(legacy_token.refresh_token),
            }
        )
        credential = save_external_credential(
            session=session,
            user=user,
            provider="github",
            secret_payload=payload,
            credential_type="oauth2",
            expires=legacy_token.expires,
            refresh_token_expires=legacy_token.refresh_token_expires,
        )
    if refresh_due(credential):
        logger.info(f"Refreshing GitHub token for {user.email}")
        tokens = json.loads(decrypt_secret(credential.secret_payload))
        try:
            resp = requests.post(
                "https://github.com/login/oauth/access_token",
                json=dict(
                    client_id=settings.GH_CLIENT_ID,
                    client_secret=settings.GH_CLIENT_SECRET,
                    grant_type="refresh_token",
                    refresh_token=tokens["refresh_token"],
                ),
                timeout=15,
            )
            logger.info(
                f"GitHub token refresh status code: {resp.status_code}"
            )
            gh_resp = token_resp_text_to_dict(resp.text)
        # A ValueError is from a body that isn't a token response, e.g., an
        # error page
        except (requests.RequestException, ValueError) as e:
            logger.warning(f"GitHub token refresh failed: {e}")
            raise HTTPException(502, "Couldn't reach GitHub")
        if "error" not in gh_resp and "access_token" not in gh_resp:
            raise HTTPException(502, "Couldn't refresh GitHub token")
        logger.info(
            f"GitHub token refresh response keys: {list(gh_resp.keys())}"
        )
        # Handle failure
        if "error" in gh_resp:
            msg = (
                f"{gh_resp['error']}: "
                f"{gh_resp['error_description'].replace('+', ' ')}"
            )
            logger.error(msg)
            if gh_resp["error"] == "bad_refresh_token":
                logger.info(f"Bad refresh token for {user.email}")
                logger.info(f"Deleting bad GitHub credential for {user.email}")
                session.delete(credential)
                session.commit()
            raise HTTPException(401, "GitHub token refresh failed")
        # Save refreshed token
        save_github_token(session=session, user=user, github_resp=gh_resp)
    tokens = json.loads(decrypt_secret(credential.secret_payload))
    return tokens["access_token"]


def save_github_token(
    session: Session, user: User, github_resp: dict
) -> UserExternalCredential:
    """Save GitHub OAuth token to new UserExternalCredential table."""
    now = utcnow()
    expires = now + timedelta(seconds=int(github_resp["expires_in"]))
    rt_expires = now + timedelta(
        seconds=int(github_resp["refresh_token_expires_in"])
    )
    payload = json.dumps(
        {
            "access_token": github_resp["access_token"],
            "refresh_token": github_resp["refresh_token"],
        }
    )
    return save_external_credential(
        session=session,
        user=user,
        provider="github",
        secret_payload=payload,
        credential_type="oauth2",
        expires=expires,
        refresh_token_expires=rt_expires,
    )


def get_invenio_oauth_client(
    service: calkit.invenio.ServiceName,
) -> tuple[str, str] | None:
    """Get the ID and secret of the hub's OAuth client on an InvenioRDM
    service, e.g., Zenodo, or None if it has none.
    """
    client_id = getattr(settings, f"{service.upper()}_CLIENT_ID")
    client_secret = getattr(settings, f"{service.upper()}_CLIENT_SECRET")
    if not client_id or not client_secret:
        return None
    return client_id, client_secret


def get_invenio_site_url(service: calkit.invenio.ServiceName) -> str:
    """Get the URL of the instance of an InvenioRDM service, e.g., Zenodo,
    the hub connects accounts on, which is the only one their tokens work on.
    """
    if service == "caltechdata":
        url = settings.CALTECHDATA_URL
        return (url or calkit.invenio.SITE_URLS[service]["production"]).rstrip(
            "/"
        )
    return calkit.invenio.get_site_url(
        service, production=settings.ENVIRONMENT == "production"
    )


def get_invenio_token(
    session: Session, user: User, service: calkit.invenio.ServiceName
) -> str:
    """Get a user's token for an InvenioRDM service, e.g., Zenodo, refreshing
    it if needed.
    """
    name = calkit.releases.SERVICES[service]["name"]
    query = (
        select(UserExternalCredential)
        .where(
            UserExternalCredential.user_id == user.id,
            UserExternalCredential.provider == service,
            UserExternalCredential.label == "default",
        )
        .with_for_update()
    )
    credential = session.exec(query).first()
    # Zenodo tokens used to have their own table
    if (
        credential is None
        and service == "zenodo"
        and user.zenodo_token is not None
    ):
        logger.info(
            f"Migrating {user.email} Zenodo token to new credential system"
        )
        payload = json.dumps(
            {
                "access_token": decrypt_secret(user.zenodo_token.access_token),
                "refresh_token": decrypt_secret(
                    user.zenodo_token.refresh_token
                ),
            }
        )
        credential = save_external_credential(
            session=session,
            user=user,
            provider="zenodo",
            secret_payload=payload,
            credential_type="oauth2",
            expires=user.zenodo_token.expires,
            refresh_token_expires=user.zenodo_token.refresh_token_expires,
        )
    if credential is None:
        raise HTTPException(401, f"User needs to authenticate with {name}")
    tokens = json.loads(decrypt_secret(credential.secret_payload))
    # Early enough for a request made with it to arrive before it expires
    needs_refresh = credential.expires is not None and credential.expires <= (
        utcnow() + timedelta(minutes=5)
    )
    if not needs_refresh:
        return str(tokens["access_token"])
    client = get_invenio_oauth_client(service)
    if client is None:
        raise HTTPException(501, f"{name} isn't configured on this hub")
    if not tokens.get("refresh_token"):
        raise HTTPException(401, f"{name} token expired; reconnect {name}")
    logger.info(f"Refreshing {name} token for {user.email}")
    client_id, client_secret = client
    try:
        resp = requests.post(
            f"{get_invenio_site_url(service)}/oauth/token",
            data=dict(
                client_id=client_id,
                client_secret=client_secret,
                grant_type="refresh_token",
                refresh_token=tokens["refresh_token"],
            ),
            timeout=15,
        )
    except requests.RequestException as e:
        logger.error(f"Failed to reach {name}: {e}")
        raise HTTPException(503, f"{name} unavailable") from e
    logger.info(f"Refreshed {name} token; status code: {resp.status_code}")
    # An outage isn't the connection's fault
    if resp.status_code >= 500:
        raise HTTPException(503, f"{name} unavailable")
    try:
        token_resp = resp.json()
    except JSONDecodeError:
        token_resp = {}
    if resp.status_code != 200:
        error = token_resp.get("error", "Failed to authenticate")
        logger.error(
            f"Failed to refresh {name} token for {user.email}: {error}"
        )
        # A refresh token that's been refused won't work later either
        if error == "invalid_grant":
            logger.info(f"Deleting invalid {name} credential for {user.email}")
            session.delete(credential)
            session.commit()
        raise HTTPException(
            401,
            f"{name} token refresh failed. Please reconnect your account.",
        )
    save_invenio_token(session, user=user, service=service, resp=token_resp)
    return str(token_resp["access_token"])


def save_invenio_token(
    session: Session,
    user: User,
    service: calkit.invenio.ServiceName,
    resp: dict[str, Any],
) -> None:
    """Save an OAuth token response from an InvenioRDM service, e.g., Zenodo,
    keeping the refresh token and account details when the response doesn't
    include them.
    """
    existing = get_external_credential(
        session=session, user=user, provider=service
    )
    refresh_token = resp.get("refresh_token")
    scopes = resp.get("scope")
    account_id = None
    metadata = None
    if existing is not None:
        scopes = scopes or existing.scopes
        account_id = existing.provider_account_id
        metadata = existing.metadata_json
        if not refresh_token:
            refresh_token = json.loads(
                decrypt_secret(existing.secret_payload)
            ).get("refresh_token")
    # Whose token it is, with their email only if that scope was granted
    account = resp.get("user") or {}
    if account.get("id") is not None:
        account_id = str(account["id"])
        metadata = {"login": account["email"]} if "email" in account else None
    expires = None
    if resp.get("expires_in"):
        expires = utcnow() + timedelta(seconds=int(resp["expires_in"]))
    save_external_credential(
        session=session,
        user=user,
        provider=service,
        secret_payload=json.dumps(
            {
                "access_token": resp["access_token"],
                "refresh_token": refresh_token,
            }
        ),
        credential_type="oauth2",
        scopes=scopes or None,
        provider_account_id=account_id,
        metadata_json=metadata,
        expires=expires,
    )


def get_overleaf_token(session: Session, user: User) -> str:
    """Get a user's decrypted Overleaf token. Tries new UserExternalCredential
    table first, falls back to legacy UserOverleafToken.
    """
    # Try new credential system first
    credential = get_external_credential(
        session=session,
        user=user,
        provider="overleaf",
        label="default",
    )
    # Fall back to legacy table if not in new system
    if credential is None:
        logger.info(
            f"No UserExternalCredential for {user.email}, checking legacy "
            "Overleaf table"
        )
        if user.overleaf_token is None:
            raise HTTPException(404, "User has no Overleaf token saved")
        # Migrate from legacy to new system
        logger.info(
            f"Migrating {user.email} Overleaf token to new credential system"
        )
        payload = json.dumps(
            {
                "access_token": decrypt_secret(
                    user.overleaf_token.access_token
                ),
            }
        )
        credential = save_external_credential(
            session=session,
            user=user,
            provider="overleaf",
            secret_payload=payload,
            credential_type="pat",
            expires=user.overleaf_token.expires,
        )
    tokens = json.loads(decrypt_secret(credential.secret_payload))
    return tokens["access_token"]


def save_overleaf_token(
    session: Session, user: User, token: str, expires: datetime | None
):
    """Save Overleaf PAT to UserExternalCredential table."""
    payload = json.dumps({"access_token": token})
    save_external_credential(
        session=session,
        user=user,
        provider="overleaf",
        secret_payload=payload,
        credential_type="pat",
        expires=expires,
    )


# Label of an Overleaf browser session, kept apart from the Git token so
# either can be replaced without the other
_OVERLEAF_SESSION_LABEL = "session"


def get_overleaf_session_credential(
    session: Session, user: User
) -> UserExternalCredential | None:
    """Get a user's saved Overleaf browser session, still encrypted."""
    return get_external_credential(
        session=session,
        user=user,
        provider="overleaf",
        label=_OVERLEAF_SESSION_LABEL,
    )


def get_overleaf_session(session: Session, user: User) -> str:
    """Get a user's decrypted Overleaf browser session cookie."""
    credential = get_overleaf_session_credential(session=session, user=user)
    if credential is None:
        raise HTTPException(404, "User has no Overleaf session saved")
    payload = json.loads(decrypt_secret(credential.secret_payload))
    cookie: str = payload["session"]
    return cookie


def save_overleaf_session(session: Session, user: User, cookie: str) -> None:
    """Save an Overleaf browser session cookie, for syncing without Overleaf
    Premium.
    """
    save_external_credential(
        session=session,
        user=user,
        provider="overleaf",
        secret_payload=json.dumps({"session": cookie}),
        credential_type="session",
        label=_OVERLEAF_SESSION_LABEL,
    )


def get_overleaf_auth(session: Session, user: User) -> str | WebClient:
    """Get a user's Overleaf Git token, or, without one, a client for their
    saved browser session.
    """
    try:
        return get_overleaf_token(session=session, user=user)
    except HTTPException:
        pass
    try:
        return WebClient(get_overleaf_session(session=session, user=user))
    except HTTPException:
        raise HTTPException(401, "Overleaf token not found")


# What Google Drive and Slides access needs, for files the hub creates or
# the user opens with it
GOOGLE_DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"


def get_google_token(session: Session, user: User) -> str:
    """Get a user's decrypted Google access token, automatically refreshing if
    necessary.
    """
    credential = get_external_credential(
        session=session,
        user=user,
        provider="google",
        label="default",
    )
    if credential is None:
        raise HTTPException(401, "User needs to authenticate with Google")
    # Check if refresh needed
    needs_refresh = (
        credential.expires is not None
        and (utcnow() + timedelta(minutes=5)) >= credential.expires
    )
    if needs_refresh:
        logger.info(f"Refreshing Google token for {user.email}")
        tokens = json.loads(decrypt_secret(credential.secret_payload))
        resp = requests.post(
            "https://oauth2.googleapis.com/token",
            data=dict(
                client_id=settings.GOOGLE_CLIENT_ID,
                client_secret=settings.GOOGLE_CLIENT_SECRET,
                grant_type="refresh_token",
                refresh_token=tokens["refresh_token"],
            ),
            timeout=15,
        )
        logger.info(f"Google token refresh status code: {resp.status_code}")
        # Handle failure
        if resp.status_code != 200:
            try:
                error_data = resp.json()
                msg = error_data.get(
                    "error_description", "Failed to refresh token"
                )
                error_code = error_data.get("error")
            except Exception:
                msg = "Failed to refresh token"
                error_code = None
            logger.error(
                f"Failed to refresh Google token for {user.email}: {msg}"
            )
            # Delete credential if refresh token is invalid
            if error_code in ["invalid_grant", "invalid_token"]:
                logger.info(
                    f"Deleting invalid Google credential for {user.email}"
                )
                session.delete(credential)
                session.commit()
            raise HTTPException(
                401,
                "Google token refresh failed. Please reconnect your account.",
            )
        google_resp = resp.json()
        # Preserve existing refresh_token if Google doesn't return a new one
        if "refresh_token" not in google_resp:
            tokens = json.loads(decrypt_secret(credential.secret_payload))
            google_resp["refresh_token"] = tokens.get("refresh_token")
        save_google_token(session=session, user=user, google_resp=google_resp)
        # Re-fetch the updated credential
        credential = get_external_credential(
            session=session,
            user=user,
            provider="google",
            label="default",
        )
        if credential is None:
            raise HTTPException(500, "Failed to save Google token")
    tokens = json.loads(decrypt_secret(credential.secret_payload))
    return tokens["access_token"]


def save_google_token(
    session: Session,
    user: User,
    google_resp: dict[str, Any],
    verified_email: str | None = None,
) -> None:
    """Save Google OAuth token to UserExternalCredential table.

    Preserves existing refresh_token when Google doesn't return a new one
    (Google often omits refresh_token on subsequent authorizations).

    ``verified_email`` is the address Google reported as verified, when the
    caller fetched the profile and checked it. It's kept on the credential
    as what this account has proven about its email, and is carried over
    rather than cleared when a later save doesn't know it.
    """
    now = utcnow()
    # Google's expires_in is in seconds
    expires = now + timedelta(seconds=int(google_resp["expires_in"]))
    existing_cred = get_external_credential(
        session=session,
        user=user,
        provider="google",
        label="default",
    )
    # Preserve existing refresh_token if not provided in response
    refresh_token = google_resp.get("refresh_token")
    if not refresh_token and existing_cred:
        try:
            existing_tokens = json.loads(
                decrypt_secret(existing_cred.secret_payload)
            )
            refresh_token = existing_tokens.get("refresh_token")
        except Exception:
            pass
    if verified_email is None and existing_cred is not None:
        verified_email = existing_cred.provider_account_id
    # Every Google authorization asks for the scopes granted before too, so
    # one token holds them all, and a response that doesn't list its scopes
    # keeps the ones recorded
    scopes = google_resp.get("scope")
    if scopes is None and existing_cred is not None:
        scopes = existing_cred.scopes
    payload = json.dumps(
        {
            "access_token": google_resp["access_token"],
            "refresh_token": refresh_token,
        }
    )
    save_external_credential(
        session=session,
        user=user,
        provider="google",
        secret_payload=payload,
        credential_type="oauth2",
        scopes=scopes,
        provider_account_id=verified_email,
        expires=expires,
    )


def get_google_scopes(session: Session, user: User) -> set[str]:
    """The scopes a user has granted the hub's Google token, e.g.,
    ``GOOGLE_DRIVE_SCOPE``, which signing in with Google alone doesn't.
    """

    def get_credential() -> UserExternalCredential | None:
        return get_external_credential(
            session=session, user=user, provider="google", label="default"
        )

    credential = get_credential()
    if credential is None:
        return set()
    # One saved before the hub recorded scopes has them looked up once,
    # refreshing it first if needed, which records them itself
    if not credential.scopes:
        token = get_google_token(session=session, user=user)
        credential = get_credential()
        if credential is not None and not credential.scopes:
            try:
                resp = requests.get(
                    "https://oauth2.googleapis.com/tokeninfo",
                    params={"access_token": token},
                    timeout=15,
                )
                scopes = resp.json().get("scope") if resp.ok else None
            except (requests.RequestException, ValueError):
                scopes = None
            if scopes:
                credential.scopes = scopes
                session.add(credential)
                session.commit()
    if credential is None or not credential.scopes:
        return set()
    return set(credential.scopes.split())


def get_google_client(session: Session, user: User) -> calkit.google.Client:
    """A client for the user's Google Workspace files, which needs Drive
    connected, not just signing in with Google.

    Not being connected is a 403, since the CLI takes a 401 to mean its own
    login expired.
    """
    try:
        token = get_google_token(session=session, user=user)
    except HTTPException:
        raise HTTPException(403, calkit.google.CONNECT_ADVICE)
    if GOOGLE_DRIVE_SCOPE not in get_google_scopes(session=session, user=user):
        raise HTTPException(403, calkit.google.CONNECT_ADVICE)
    return calkit.google.Client(token)


def get_google_file_export(
    client: calkit.google.Client, file_id: str, format: str
) -> Response:
    """A Google Workspace file exported to the extension ``format``, e.g.,
    'png', which must be one its kind can be exported to.
    """
    try:
        kind = client.get_file_info(file_id)["kind"]
        mime_type = calkit.google.get_export_mime_type(kind, f"x.{format}")
        content = client.export_file(file_id, mime_type)
    except calkit.google.GoogleError as e:
        raise_google_error(e)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return Response(content=content, media_type=mime_type)


@contextmanager
def host_google_images(images: dict[str, bytes], kind: str) -> Iterator[dict]:
    """Give Google Slides or Docs URLs to copy images from, by path, which
    only work until this is done.

    They can't be guessed, and Google can't copy an image any other way.
    """
    import posixpath

    from app import storage

    try:
        mime_types = {
            path: calkit.google.get_figure_mime_type(path, kind)
            for path in images
        }
    except ValueError as e:
        raise HTTPException(422, str(e))
    if not images:
        yield {}
        return
    fs = storage.get_object_fs()
    folder = (
        f"{storage.get_storage_root()}/{storage.GOOGLE_SLIDES_FIGURES_DIR}"
    )
    fpaths = {
        path: f"{folder}/{uuid.uuid4().hex}/{posixpath.basename(path)}"
        for path in images
    }
    written = []
    try:
        urls = {}
        for path, content in images.items():
            fpath = fpaths[path]
            storage.write_object(fpath, content, mime_types[path], fs=fs)
            written.append(fpath)
            urls[path] = storage.get_object_url(fpath, expires=600, fs=fs)
        yield urls
    except calkit.google.GoogleError as e:
        # Google can't fetch from object storage on a developer's machine
        if settings.ENVIRONMENT == "local":
            e.args = (
                f"{e} Google can't reach a local hub's object storage, so "
                "try this on staging.",
            )
        raise_google_error(e)
    finally:
        for fpath in written:
            fs.rm(fpath)


def edit_google_document(
    get_client: Callable[[], calkit.google.Client],
    document_id: str,
    req: GoogleDocumentEditsPost,
) -> dict[str, Any]:
    """Edit a Google Docs document, returning what
    ``calkit.google.Client.edit_document`` does.
    """
    try:
        images = {
            path: base64.b64decode(content, validate=True)
            for path, content in req.images.items()
        }
    except ValueError:
        raise HTTPException(422, "Images must be in base64")
    client = get_client()
    try:
        with host_google_images(images, "document") as urls:
            return dict(
                client.edit_document(
                    document_id, req.requests, req.revision_id, urls
                )
            )
    except calkit.google.GoogleError as e:
        raise_google_error(e)


def put_google_slides_figure(
    get_client: Callable[[], calkit.google.Client],
    presentation_id: str,
    path: str,
    content: bytes,
    project: str | None = None,
) -> dict[str, Any]:
    """Put the latest version of a project figure in a Google Slides
    presentation, linked to the ``project`` the caller names, e.g.,
    'calkit://calkit.io/alice/wake', returning what
    ``calkit.google.Client.put_figure`` does.

    The client is made only once the figure is known to be one Slides can
    show, since making it can refresh the Google token.
    """
    try:
        calkit.google.get_figure_mime_type(path)
    except ValueError as e:
        raise HTTPException(422, str(e))
    client = get_client()
    with host_google_images({path: content}, "presentation") as urls:
        return dict(
            client.put_figure(
                presentation_id,
                path,
                urls[path],
                calkit.presentations.parse_project_uri(project),
            )
        )


def raise_google_error(e: calkit.google.GoogleError) -> NoReturn:
    # Google's own 5xx is the hub failing to reach something upstream, and
    # its 401 is the Google connection, not the user's login
    status_code = 502 if e.status_code >= 500 else e.status_code
    if status_code == 401:
        status_code = 403
    raise HTTPException(status_code, str(e))


def check_external_account_unclaimed(
    session: Session, user: User, provider: str, provider_account_id: str
) -> None:
    """Refuse connecting an account on a service that's connected to another
    Calkit user, since each can only belong to one.
    """
    others = session.exec(
        select(UserExternalCredential).where(
            UserExternalCredential.provider == provider,
            UserExternalCredential.user_id != user.id,
            func.lower(UserExternalCredential.provider_account_id)
            == provider_account_id.lower(),
        )
    ).first()
    if others is not None:
        raise HTTPException(
            409, "That account is connected to another Calkit account"
        )


HF_TOKEN_URL = "https://huggingface.co/oauth/token"


def save_huggingface_token(
    session: Session,
    user: User,
    hf_resp: dict[str, Any],
    new_login: bool = False,
) -> None:
    """Save a Hugging Face OAuth token response, keeping the existing refresh
    token and account details when the response doesn't include them.

    A new login can't replace the HF account storage is using.
    """
    existing = get_external_credential(
        session=session, user=user, provider="huggingface"
    )
    refresh_token = hf_resp.get("refresh_token")
    if not refresh_token and existing is not None:
        refresh_token = json.loads(
            decrypt_secret(existing.secret_payload)
        ).get("refresh_token")
    # The username and orgs are what storage can be created under
    headers = {"Authorization": f"Bearer {hf_resp['access_token']}"}
    try:
        resp = requests.get(
            "https://huggingface.co/oauth/userinfo",
            headers=headers,
            timeout=15,
        )
    except requests.RequestException:
        resp = None
    if resp is not None and resp.ok:
        info = resp.json()
        username = info.get("preferred_username")
        orgs = [
            org.get("preferred_username")
            for org in info.get("orgs", [])
            if org.get("preferred_username")
        ]
        metadata = {"orgs": orgs}
    elif existing is not None and not new_login:
        username = existing.provider_account_id
        metadata = existing.metadata_json or {}
    else:
        raise HTTPException(502, "Failed to get Hugging Face account info")
    if new_login:
        check_external_account_unclaimed(
            session, user, "huggingface", str(username)
        )
    if (
        new_login
        and existing is not None
        and existing.provider_account_id
        and str(username).lower() != existing.provider_account_id.lower()
    ):
        from app.storage import get_credential_resources

        if get_credential_resources(session, user.id, provider="huggingface"):
            raise HTTPException(
                409,
                "Storage uses Hugging Face account "
                f"{existing.provider_account_id}; disconnect first",
            )
    expires_in = hf_resp.get("expires_in")
    save_external_credential(
        session=session,
        user=user,
        provider="huggingface",
        secret_payload=json.dumps(
            {
                "access_token": hf_resp["access_token"],
                "refresh_token": refresh_token,
            }
        ),
        credential_type="oauth2",
        scopes=hf_resp.get("scope"),
        provider_account_id=username,
        metadata_json=metadata,
        expires=(
            utcnow() + timedelta(seconds=int(expires_in))
            if expires_in
            else None
        ),
    )


def get_huggingface_token(session: Session, user: User) -> str:
    """Get a user's Hugging Face access token, refreshing it if needed."""

    def get_needs_refresh(credential: UserExternalCredential) -> bool:
        return (
            credential.expires is not None
            and (utcnow() + timedelta(minutes=5)) >= credential.expires
        )

    credential = get_external_credential(
        session=session, user=user, provider="huggingface"
    )
    if credential is None:
        raise HTTPException(
            401, "User needs to authenticate with Hugging Face"
        )
    if not get_needs_refresh(credential):
        tokens = json.loads(decrypt_secret(credential.secret_payload))
        return str(tokens["access_token"])
    # Concurrent refreshes take turns under a row lock, like in
    # `get_github_token`, since a rejected refresh disconnects the account
    credential_id = credential.id
    session.expire(credential)
    credential = session.exec(
        select(UserExternalCredential)
        .where(UserExternalCredential.id == credential_id)
        .with_for_update()
    ).first()
    if credential is None:
        raise HTTPException(
            401, "User needs to authenticate with Hugging Face"
        )
    tokens = json.loads(decrypt_secret(credential.secret_payload))
    if not get_needs_refresh(credential):
        return str(tokens["access_token"])
    if not tokens.get("refresh_token"):
        raise HTTPException(
            401,
            "Hugging Face token expired. Please reconnect your account.",
        )
    logger.info(f"Refreshing Hugging Face token for {user.email}")
    try:
        resp = requests.post(
            HF_TOKEN_URL,
            data=dict(
                grant_type="refresh_token",
                refresh_token=tokens["refresh_token"],
            ),
            auth=(
                settings.HF_CLIENT_ID or "",
                settings.HF_CLIENT_SECRET or "",
            ),
            timeout=15,
        )
    except requests.RequestException as e:
        logger.error(f"Failed to reach Hugging Face: {e}")
        raise HTTPException(503, "Hugging Face unavailable") from e
    if resp.status_code != 200:
        logger.error(
            f"Failed to refresh Hugging Face token for {user.email}: "
            f"{resp.status_code} {resp.text[:200]}"
        )
        if resp.status_code not in (400, 401):
            raise HTTPException(503, "Hugging Face unavailable")
        session.delete(credential)
        session.commit()
        raise HTTPException(
            401,
            "Hugging Face token refresh failed. "
            "Please reconnect your account.",
        )
    hf_resp = resp.json()
    save_huggingface_token(session=session, user=user, hf_resp=hf_resp)
    return str(hf_resp["access_token"])


BOX_TOKEN_URL = "https://api.box.com/oauth2/token"
BOX_API_URL = "https://api.box.com/2.0"
# Box refresh tokens lapse after this long unused
BOX_REFRESH_TOKEN_LIFETIME = timedelta(days=60)


def save_box_token(
    session: Session,
    user: User,
    box_resp: dict[str, Any],
    new_login: bool = False,
) -> None:
    """Save a Box OAuth token response.

    Box refresh tokens are single-use, so each response replaces the last.
    A new login can't replace the Box account storage is using.
    """
    existing = get_external_credential(
        session=session, user=user, provider="box"
    )
    headers = {"Authorization": f"Bearer {box_resp['access_token']}"}
    try:
        resp = requests.get(
            f"{BOX_API_URL}/users/me",
            params={"fields": "id,login,name,enterprise"},
            headers=headers,
            timeout=15,
        )
    except requests.RequestException:
        resp = None
    if resp is not None and resp.ok:
        info = resp.json()
        account_id = str(info["id"])
        # The enterprise, e.g., a university, decides which apps its users
        # can authorize
        enterprise = info.get("enterprise") or {}
        metadata = {
            "login": info.get("login"),
            "name": info.get("name"),
            "enterprise": enterprise.get("name"),
        }
    elif existing is not None and not new_login:
        account_id = str(existing.provider_account_id)
        metadata = existing.metadata_json or {}
    else:
        raise HTTPException(502, "Failed to get Box account info")
    if new_login:
        check_external_account_unclaimed(session, user, "box", account_id)
    if (
        new_login
        and existing is not None
        and existing.provider_account_id
        and account_id != existing.provider_account_id
    ):
        from app.storage import get_credential_resources

        if get_credential_resources(session, user.id, provider="box"):
            login = (existing.metadata_json or {}).get("login")
            raise HTTPException(
                409,
                f"Storage uses Box account {login}; disconnect first",
            )
    now = utcnow()
    save_external_credential(
        session=session,
        user=user,
        provider="box",
        secret_payload=json.dumps(
            {
                "access_token": box_resp["access_token"],
                "refresh_token": box_resp["refresh_token"],
            }
        ),
        credential_type="oauth2",
        provider_account_id=account_id,
        metadata_json=metadata,
        expires=now + timedelta(seconds=int(box_resp["expires_in"])),
        refresh_token_expires=now + BOX_REFRESH_TOKEN_LIFETIME,
    )


def get_box_token(session: Session, user: User, force: bool = False) -> str:
    """Get a user's Box access token, refreshing it if needed, or always
    with ``force``, e.g., to keep an unused connection from lapsing.
    """

    def get_needs_refresh(credential: UserExternalCredential) -> bool:
        return force or (
            credential.expires is not None
            and (utcnow() + timedelta(minutes=5)) >= credential.expires
        )

    credential = get_external_credential(
        session=session, user=user, provider="box"
    )
    if credential is None:
        raise HTTPException(401, "User needs to authenticate with Box")
    tokens = json.loads(decrypt_secret(credential.secret_payload))
    if not tokens.get("refresh_token"):
        raise HTTPException(401, "Box connection lapsed; reconnect Box")
    if not get_needs_refresh(credential):
        return str(tokens["access_token"])
    # Concurrent refreshes take turns under a row lock, since each refresh
    # token works once, and a second refresh with it would disconnect the
    # account
    credential_id = credential.id
    updated = credential.updated
    session.expire(credential)
    credential = session.exec(
        select(UserExternalCredential)
        .where(UserExternalCredential.id == credential_id)
        .with_for_update()
    ).first()
    if credential is None:
        raise HTTPException(401, "User needs to authenticate with Box")
    tokens = json.loads(decrypt_secret(credential.secret_payload))
    # Another request refreshed it while this one waited
    if credential.updated != updated or not get_needs_refresh(credential):
        return str(tokens["access_token"])
    logger.info(f"Refreshing Box token for {user.email}")
    try:
        resp = requests.post(
            BOX_TOKEN_URL,
            data=dict(
                grant_type="refresh_token",
                refresh_token=tokens["refresh_token"],
                client_id=settings.BOX_CLIENT_ID or "",
                client_secret=settings.BOX_CLIENT_SECRET or "",
            ),
            timeout=15,
        )
    except requests.RequestException as e:
        logger.error(f"Failed to reach Box: {e}")
        raise HTTPException(503, "Box unavailable") from e
    if resp.status_code != 200:
        logger.error(
            f"Failed to refresh Box token for {user.email}: "
            f"{resp.status_code} {resp.text[:200]}"
        )
        try:
            error = resp.json().get("error")
        except ValueError:
            error = None
        # Anything else, e.g., the hub's own client credentials being wrong,
        # isn't the connection's fault
        if error != "invalid_grant":
            raise HTTPException(503, "Box unavailable")
        # Kept, without its tokens, so which Box account the storage it
        # reaches is in is still known when the user reconnects
        credential.secret_payload = encrypt_secret(json.dumps({}))
        credential.expires = None
        credential.refresh_token_expires = None
        session.add(credential)
        session.commit()
        app.mixpanel.user_connection_lapsed(user, "box")
        raise HTTPException(401, "Box connection lapsed; reconnect Box")
    box_resp = resp.json()
    save_box_token(session=session, user=user, box_resp=box_resp)
    return str(box_resp["access_token"])


def refresh_idle_box_tokens() -> int:
    """Refresh Box connections nobody has used for a month, so they don't
    lapse at 60 days. Run daily on the worker, by ``app.cron``. Returns how
    many were refreshed.
    """
    from app.db import engine

    n_refreshed = 0
    with Session(engine) as session:
        credentials = session.exec(
            select(UserExternalCredential).where(
                UserExternalCredential.provider == "box",
                col(UserExternalCredential.refresh_token_expires)
                < utcnow() + timedelta(days=30),
            )
        ).all()
        for credential in credentials:
            try:
                get_box_token(session, credential.user, force=True)
                n_refreshed += 1
            except HTTPException as e:
                logger.warning(
                    f"Failed to refresh Box token for "
                    f"{credential.user.email}: {e.detail}"
                )
    logger.info(f"Refreshed {n_refreshed} idle Box connections")
    return n_refreshed


def revoke_box_token(credential: UserExternalCredential) -> None:
    """Revoke a Box connection's tokens at Box, so they stop working there
    too. Best effort, since the connection is being removed either way.
    """
    try:
        tokens = json.loads(decrypt_secret(credential.secret_payload))
    except ValueError as e:
        logger.warning(f"Failed to read Box token to revoke: {e}")
        return
    for token in (tokens.get("refresh_token"), tokens.get("access_token")):
        if not token:
            continue
        try:
            requests.post(
                "https://api.box.com/oauth2/revoke",
                data={
                    "client_id": settings.BOX_CLIENT_ID or "",
                    "client_secret": settings.BOX_CLIENT_SECRET or "",
                    "token": token,
                },
                timeout=15,
            )
        except requests.RequestException as e:
            logger.warning(f"Failed to revoke Box token: {e}")


def revoke_google_token(credential: UserExternalCredential) -> None:
    """Revoke Calkit's access to a Google account at Google, so it's gone
    from the user's third-party connections there too. Best effort, since
    the credential is being removed either way.
    """
    try:
        tokens = json.loads(decrypt_secret(credential.secret_payload))
    except ValueError as e:
        logger.warning(f"Failed to read Google token to revoke: {e}")
        return
    # Revoking the refresh token revokes the whole grant, access tokens too
    token = tokens.get("refresh_token") or tokens.get("access_token")
    if not token:
        return
    try:
        resp = requests.post(
            "https://oauth2.googleapis.com/revoke",
            data={"token": token},
            timeout=15,
        )
    except requests.RequestException as e:
        logger.warning(f"Failed to revoke Google token: {e}")
        return
    if not resp.ok:
        logger.warning(f"Failed to revoke Google token: {resp.status_code}")


def save_zotero_request_token(
    session: Session, user: User, request_token: dict[str, str]
) -> None:
    """Stash an in-progress Zotero OAuth 1.0a request token.

    Its secret is needed to sign the access token request once the user comes
    back from Zotero, and must never reach the browser, so it's kept against
    the user under a separate label until the flow finishes.
    """
    payload = json.dumps(
        {
            "oauth_token": request_token["oauth_token"],
            "oauth_token_secret": request_token["oauth_token_secret"],
        }
    )
    save_external_credential(
        session=session,
        user=user,
        provider="zotero",
        secret_payload=payload,
        credential_type="oauth1_request",
        label="pending",
    )


def get_zotero_request_token(session: Session, user: User) -> dict[str, str]:
    """Read a user's stashed Zotero request token."""
    credential = get_external_credential(
        session=session,
        user=user,
        provider="zotero",
        label="pending",
    )
    if credential is None:
        raise HTTPException(400, "No Zotero authorization is in progress")
    return json.loads(decrypt_secret(credential.secret_payload))


def get_zotero_api_key(session: Session, user: User) -> str:
    """Get a user's decrypted Zotero API key.

    Zotero's OAuth 1.0a keys don't expire, so there's nothing to refresh.
    """
    credential = get_external_credential(
        session=session,
        user=user,
        provider="zotero",
        label="default",
    )
    if credential is None:
        raise HTTPException(401, "User needs to authenticate with Zotero")
    payload = json.loads(decrypt_secret(credential.secret_payload))
    return payload["api_key"]


def get_zotero_api_key_and_user_id(
    session: Session, user: User
) -> tuple[str, str]:
    """Get a user's Zotero API key together with their Zotero user ID.

    The user ID (Zotero's ``userID``, stored as ``provider_account_id``) is the
    library ID for their personal library and is needed to list their groups.
    """
    credential = get_external_credential(
        session=session,
        user=user,
        provider="zotero",
        label="default",
    )
    if credential is None or credential.provider_account_id is None:
        raise HTTPException(401, "User needs to authenticate with Zotero")
    payload = json.loads(decrypt_secret(credential.secret_payload))
    return payload["api_key"], credential.provider_account_id


def save_zotero_api_key(
    session: Session, user: User, zotero_resp: dict[str, str]
) -> None:
    """Save the API key Zotero returns from the access token step.

    The request token that earned the key is spent at this point, so it's
    cleared here too.
    """
    pending = get_external_credential(
        session=session,
        user=user,
        provider="zotero",
        label="pending",
    )
    if pending is not None:
        session.delete(pending)
        session.commit()
    payload = json.dumps({"api_key": zotero_resp["oauth_token_secret"]})
    save_external_credential(
        session=session,
        user=user,
        provider="zotero",
        secret_payload=payload,
        credential_type="oauth1",
        provider_account_id=str(zotero_resp["userID"]),
        metadata_json={"username": zotero_resp.get("username")},
    )


def check_user_subscription_active(session: Session, user: User) -> bool:
    logger.info(f"Checking subscription for {user.email}")
    subscription = user.subscription
    if subscription is None:
        logger.info(f"{user.email} has no subscription")
        return False
    if subscription.plan_id == 0:
        logger.info(f"{user.email} has a free subscription")
        return True
    if subscription.price == 0 and subscription.paid_until is None:
        logger.info(f"{user.email} has a comp with no end date")
        return True
    if (
        subscription.paid_until is not None
        and subscription.paid_until >= utcnow()
    ):
        return True
    # Check with Stripe if the subscription has been paid
    stripe_subs = [
        sub
        for customer in app.stripe.get_user_customers(user)
        for sub in app.stripe.get_customer_subscriptions(
            customer_id=customer.id, status="active"
        )
    ]
    if not stripe_subs:
        return False
    sub_period_end_timestamps = [sub.current_period_end for sub in stripe_subs]
    subscription.paid_until = datetime.fromtimestamp(
        max(sub_period_end_timestamps)
    )
    session.commit()
    return True


# How long a second factor entered in a session covers sensitive actions
SECOND_FACTOR_HOURS = 12
# The HttpOnly cookie that holds a session's proof of entering one
SECOND_FACTOR_COOKIE = "second_factor"
# Wrong authenticator codes a day, per sign-in and per account
TOTP_MAX_FAILED_ATTEMPTS = 5
WRONG_TOTP_CODES_PER_DAY = 20
# Error details the frontend recognizes, to prompt for a code or set one up
SECOND_FACTOR_SETUP_REQUIRED = "Two-factor authentication setup required"
SECOND_FACTOR_REQUIRED = "Two-factor authentication code required"


def start_totp_setup(
    session: Session, user: User, session_id: uuid.UUID
) -> str:
    """Start setting up an authenticator app, returning its secret.

    A code is also emailed, which confirming takes along with one from the
    app, so someone holding a leaked credential for the account can't add
    their own app without the user's email too. Only the sign-in that
    started it sees the secret and can finish it.
    """
    totp = user.totp
    if totp is not None and totp.confirmed_at is not None:
        raise HTTPException(409, "Two-factor authentication is already set up")
    # Otherwise the code could go to an address that isn't the user's
    if not user.email_verified:
        raise HTTPException(403, "Verify your email first")
    now = utcnow()
    # Starting again right away, e.g., after a reload, carries on with the
    # setup in progress rather than emailing another code
    if (
        totp is not None
        and (now - totp.created).total_seconds()
        < EMAIL_VERIFICATION_RESEND_SECONDS
    ):
        if totp.setup_session_id != session_id:
            raise HTTPException(
                409, "Two-factor setup was just started in another session"
            )
        return decrypt_secret(totp.secret)
    count_emailed_code(session, user)
    secret = generate_totp_secret()
    email_code = f"{secrets.randbelow(10**6):06d}"
    if totp is None:
        totp = UserTOTP(user_id=user.id, secret=encrypt_secret(secret))
    totp.secret = encrypt_secret(secret)
    totp.setup_session_id = session_id
    totp.created = now
    totp.email_code_hash = hash_email_verification_code(email_code)
    totp.email_code_expires = now + timedelta(
        minutes=EMAIL_VERIFICATION_CODE_MINUTES
    )
    totp.email_code_attempts = 0
    session.add(totp)
    session.commit()
    email_data = generate_confirm_two_factor_email(
        email_to=user.email, code=email_code
    )
    send_email(
        email_to=user.email,
        subject=email_data.subject,
        html_content=email_data.html_content,
    )
    return secret


def check_totp_setup_email_code(
    session: Session, user: User, totp: UserTOTP, code: str
) -> None:
    """Check the code emailed when setting up an authenticator app."""
    # Locked, so parallel guesses can't all get in under the limit
    session.refresh(totp, with_for_update=True)
    if totp.email_code_hash is None or totp.email_code_expires is None:
        raise HTTPException(400, "No setup code has been sent")
    if totp.email_code_expires < utcnow():
        raise HTTPException(400, "That code has expired; start setup again")
    wrong_today = count_wrong_emailed_code(session, user)
    if not hmac.compare_digest(
        totp.email_code_hash, hash_email_verification_code(code.strip())
    ):
        totp.email_code_attempts += 1
        wrong_today.count += 1
        session.add(wrong_today)
        if totp.email_code_attempts >= EMAIL_VERIFICATION_MAX_ATTEMPTS:
            totp.email_code_hash = None
            session.add(totp)
            session.commit()
            raise HTTPException(400, "Too many wrong codes; start setup again")
        session.add(totp)
        session.commit()
        raise HTTPException(400, "The emailed code isn't right")


def check_totp_code(
    session: Session,
    user: User,
    totp: UserTOTP,
    code: str,
    session_id: uuid.UUID,
) -> None:
    """Check an authenticator code, recording it as used if it's valid.

    Codes are six digits, so wrong ones are limited per day for the sign-in
    entering them, which locks only that sign-in, so a stolen one can't
    lock out the owner, and for the account, so signing in again doesn't
    give more guesses. The user hears when either runs out. A code can't be
    used twice, so one seen over a shoulder or in a log is worthless.
    """
    # Locked, so parallel guesses can't all get in under the limit, and a
    # code can't be used twice at once
    session.refresh(totp, with_for_update=True)
    wrong_today = get_daily_count(
        session,
        user,
        "wrong-totp-codes",
        WRONG_TOTP_CODES_PER_DAY,
        "Too many wrong codes today; try again tomorrow",
    )
    wrong_here = get_daily_count(
        session,
        user,
        f"totp:{session_id.hex[:27]}",
        TOTP_MAX_FAILED_ATTEMPTS,
        "Too many wrong codes; sign in again to try more",
    )
    step = match_totp_step(decrypt_secret(totp.secret), code)
    if step is None or (
        totp.last_used_step is not None and step <= totp.last_used_step
    ):
        wrong_today.count += 1
        wrong_here.count += 1
        locked = (
            wrong_today.count >= WRONG_TOTP_CODES_PER_DAY
            or wrong_here.count >= TOTP_MAX_FAILED_ATTEMPTS
        )
        session.add(wrong_today)
        session.add(wrong_here)
        session.commit()
        if locked and settings.emails_enabled:
            # Counts start over at midnight UTC
            now = utcnow()
            tomorrow = datetime.combine(
                now.date() + timedelta(days=1), datetime.min.time()
            )
            email_data = generate_two_factor_locked_email(
                email_to=user.email,
                minutes=int((tomorrow - now).total_seconds() // 60) + 1,
            )
            send_email(
                email_to=user.email,
                subject=email_data.subject,
                html_content=email_data.html_content,
            )
        raise HTTPException(400, "Invalid code")
    # This sign-in starts over, and other sign-ins' counts from before
    # today are done with
    session.delete(wrong_here)
    stale = session.exec(
        select(UserDailyCount)
        .where(UserDailyCount.user_id == user.id)
        .where(col(UserDailyCount.kind).startswith("totp:"))
        .where(UserDailyCount.day < utcnow().date())
    ).all()
    for row in stale:
        session.delete(row)
    totp.last_used_step = step
    totp.last_verified_at = utcnow()
    session.add(totp)
    session.commit()


def create_second_factor_token(user: User, session_id: uuid.UUID) -> str:
    """A token for the session that just entered a second factor."""
    return security_create_second_factor_token(
        user.id, session_id, timedelta(hours=SECOND_FACTOR_HOURS)
    )


def require_second_factor(
    user: User, session_id: uuid.UUID, token: str | None
) -> int:
    """Refuse sensitive actions unless this session entered a second
    factor recently, returning when that stops counting, in seconds since
    the epoch.

    What proves it is the token the session got when it entered a code, in
    an HttpOnly cookie, not a record on the account, so entering a code in
    one browser doesn't also vouch for every other credential the user has.
    """
    totp = user.totp
    if totp is None or totp.confirmed_at is None:
        raise HTTPException(403, SECOND_FACTOR_SETUP_REQUIRED)
    payload = decode_second_factor_token(token) if token else None
    if (
        payload is None
        or payload.get("sub") != str(user.id)
        or payload.get("sid") != str(session_id)
    ):
        raise HTTPException(403, SECOND_FACTOR_REQUIRED)
    # Tokens from before it was last set up don't count
    issued = datetime.fromtimestamp(payload.get("iat", 0), tz=UTC).replace(
        tzinfo=None
    )
    if issued < totp.confirmed_at.replace(microsecond=0):
        raise HTTPException(403, SECOND_FACTOR_REQUIRED)
    return int(payload["exp"])

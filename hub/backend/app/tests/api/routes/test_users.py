import base64
import uuid
import zlib
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import fsspec
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import mixpanel, storage, users
from app.config import settings
from app.models import User, UserCreate, UserSubscription
from app.security import verify_password
from app.tests import (
    authentication_token_from_email,
    random_email,
    random_lower_string,
    user_authentication_headers,
)


def test_get_users_superuser_me(
    client: TestClient, superuser_token_headers: dict[str, str]
) -> None:
    r = client.get("/user", headers=superuser_token_headers)
    current_user = r.json()
    assert current_user
    assert current_user["is_active"] is True
    assert current_user["is_superuser"]
    assert current_user["email"] == settings.FIRST_SUPERUSER


def test_get_users_normal_user_me(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    r = client.get("/user", headers=normal_user_token_headers)
    current_user = r.json()
    assert current_user
    assert current_user["is_active"] is True
    assert current_user["is_superuser"] is False
    assert current_user["email"] == settings.EMAIL_TEST_USER


def test_create_user_new_email(
    client: TestClient, superuser_token_headers: dict[str, str], db: Session
) -> None:
    with (
        patch("app.messaging.send_email", return_value=None),
        patch("app.config.settings.SMTP_HOST", "smtp.example.com"),
        patch("app.config.settings.SMTP_USER", "admin@example.com"),
    ):
        username = random_email()
        password = random_lower_string()
        data = {"email": username, "password": password}
        r = client.post(
            "/users",
            headers=superuser_token_headers,
            json=data,
        )
        assert 200 <= r.status_code < 300
        created_user = r.json()
        user = users.get_user_by_email(session=db, email=username)
        assert user
        assert user.email == created_user["email"]


def test_get_existing_user(
    client: TestClient, superuser_token_headers: dict[str, str], db: Session
) -> None:
    username = random_email()
    password = random_lower_string()
    user_in = UserCreate(email=username, password=password)
    user = users.create_user(session=db, user_create=user_in)
    user_id = user.id
    r = client.get(
        f"/users/{user_id}",
        headers=superuser_token_headers,
    )
    assert 200 <= r.status_code < 300
    api_user = r.json()
    existing_user = users.get_user_by_email(session=db, email=username)
    assert existing_user
    assert existing_user.email == api_user["email"]


def test_get_existing_user_current_user(
    client: TestClient, db: Session
) -> None:
    username = random_email()
    password = random_lower_string()
    user_in = UserCreate(email=username, password=password)
    user = users.create_user(session=db, user_create=user_in)
    user_id = user.id
    login_data = {
        "username": username,
        "password": password,
    }
    r = client.post("/login/access-token", data=login_data)
    tokens = r.json()
    a_token = tokens["access_token"]
    headers = {"Authorization": f"Bearer {a_token}"}
    r = client.get(
        f"/users/{user_id}",
        headers=headers,
    )
    assert 200 <= r.status_code < 300
    api_user = r.json()
    existing_user = users.get_user_by_email(session=db, email=username)
    assert existing_user
    assert existing_user.email == api_user["email"]


def test_get_existing_user_permissions_error(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    r = client.get(
        f"/users/{uuid.uuid4()}",
        headers=normal_user_token_headers,
    )
    assert r.status_code == 404


def test_create_user_existing_username(
    client: TestClient, superuser_token_headers: dict[str, str], db: Session
) -> None:
    username = random_email()
    # username = email
    password = random_lower_string()
    user_in = UserCreate(email=username, password=password)
    users.create_user(session=db, user_create=user_in)
    data = {"email": username, "password": password}
    r = client.post(
        "/users",
        headers=superuser_token_headers,
        json=data,
    )
    created_user = r.json()
    assert r.status_code == 400
    assert "_id" not in created_user


def test_create_user_by_normal_user(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    username = random_email()
    password = random_lower_string()
    data = {"email": username, "password": password}
    r = client.post(
        "/users",
        headers=normal_user_token_headers,
        json=data,
    )
    assert r.status_code == 403


def test_retrieve_users(
    client: TestClient, superuser_token_headers: dict[str, str], db: Session
) -> None:
    from app.models import Project

    username = random_email()
    password = random_lower_string()
    user_in = UserCreate(email=username, password=password)
    users.create_user(session=db, user_create=user_in)
    username2 = random_email()
    password2 = random_lower_string()
    user_in2 = UserCreate(email=username2, password=password2)
    users.create_user(session=db, user_create=user_in2)
    r = client.get("/users/", headers=superuser_token_headers)
    all_users = r.json()
    assert len(all_users["data"]) > 1
    assert "count" in all_users
    for item in all_users["data"]:
        assert "email" in item
    # Each user comes with how many projects they own, and how many of
    # those are private
    owner = users.get_user_by_email(session=db, email=username)
    assert owner is not None and owner.account is not None
    for is_public in [True, False, False]:
        db.add(
            Project(
                name=f"proj-{uuid.uuid4().hex[:8]}",
                title="Project",
                git_repo_url=f"https://github.com/someone/proj-{uuid.uuid4().hex[:8]}",
                owner_account_id=owner.account.id,
                is_public=is_public,
            )
        )
    db.commit()
    r = client.get(
        "/users/",
        headers=superuser_token_headers,
        params={"search_for": username},
    )
    by_email = {u["email"]: u for u in r.json()["data"]}
    assert by_email[username]["n_projects"] == 3
    assert by_email[username]["n_private_projects"] == 2
    r = client.get(
        "/users/",
        headers=superuser_token_headers,
        params={"search_for": username2},
    )
    assert r.json()["data"][0]["n_projects"] == 0
    # Storage usage is fetched per user, by superusers only
    url = f"/users/{owner.id}/storage"
    with patch("app.api.routes.users.get_storage_usage", return_value=1.5):
        r = client.get(url, headers=superuser_token_headers)
    assert r.status_code == 200
    assert r.json() == {"limit_gb": 10, "used_gb": 1.5}
    user2_headers = user_authentication_headers(
        client=client, email=username2, password=password2
    )
    r = client.get(url, headers=user2_headers)
    assert r.status_code == 403
    r = client.get(
        f"/users/{uuid.uuid4()}/storage", headers=superuser_token_headers
    )
    assert r.status_code == 404


def test_update_user_me(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    import re

    from app.core import utcnow
    from app.security import get_password_hash

    h = normal_user_token_headers
    user_db = db.get(
        User, uuid.UUID(client.get("/user", headers=h).json()["id"])
    )
    assert user_db
    user_db.email_verified_at = None
    db.add(user_db)
    db.commit()
    # An unverified email can be changed as is
    full_name = "Updated Name"
    email = random_email()
    data = {"full_name": full_name, "email": email}
    r = client.patch("/user", headers=h, json=data)
    assert r.status_code == 200
    updated_user = r.json()
    assert updated_user["email"] == email
    assert updated_user["full_name"] == full_name
    db.refresh(user_db)
    assert user_db.email == email
    assert user_db.full_name == full_name
    # Changing only the case keeps the address, so it's applied as is,
    # though the domain is always lowercased
    local, domain = email.split("@")
    recased = f"{local.upper()}@{domain}"
    r = client.patch("/user", headers=h, json={"email": recased})
    assert r.status_code == 200, r.text
    assert r.json()["email"] == recased
    r = client.patch("/user", headers=h, json={"email": email})
    assert r.json()["email"] == email
    # A code sent to the old address doesn't verify a new one
    db.refresh(user_db)
    if user_db.email_verification is not None:
        db.delete(user_db.email_verification)
        db.commit()
        db.refresh(user_db)
    code, _ = users.create_email_verification(session=db, user=user_db)
    email = random_email()
    r = client.patch("/user", headers=h, json={"email": email})
    assert r.status_code == 200, r.text
    r = client.post(
        "/user/email-verification/confirm", json={"code": code}, headers=h
    )
    assert r.status_code == 400
    db.refresh(user_db)
    assert not user_db.email_verified
    assert user_db.email_verification is not None
    db.delete(user_db.email_verification)
    db.commit()
    db.refresh(user_db)
    # A verified one takes a code sent to it, so a stolen session can't move
    # the account to an attacker's inbox, and the new one isn't verified
    user_db.email_verified_at = utcnow()
    db.add(user_db)
    db.commit()
    new_email = random_email()
    r = client.patch("/user", headers=h, json={"email": new_email})
    assert r.status_code == 403
    # Tokens can't change it or ask for a code, only a signed-in session
    r = client.post(
        "/user/tokens", headers=h, json={"expires_days": 1, "scope": None}
    )
    pat = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = client.post(
        "/user/email-change-code", headers=pat, json={"email": new_email}
    )
    assert r.status_code == 403
    with patch("app.users.send_email") as send:
        r = client.post(
            "/user/email-change-code", headers=h, json={"email": new_email}
        )
    assert r.status_code == 200, r.text
    assert send.call_args.kwargs["email_to"] == email
    code = re.search(r"(\d{6})$", send.call_args.kwargs["subject"])
    assert code is not None
    r = client.patch(
        "/user",
        headers=pat,
        json={"email": new_email, "email_code": code.group(1)},
    )
    assert r.status_code == 403
    r = client.patch(
        "/user", headers=h, json={"email": new_email, "email_code": "000000"}
    )
    assert r.status_code == 400
    # The code only moves the account to the address it was sent for
    r = client.patch(
        "/user",
        headers=h,
        json={"email": random_email(), "email_code": code.group(1)},
    )
    assert r.status_code == 400
    # Changing it tells the old address and ends every other sign-in, e.g.,
    # one signing in with the email in another case
    password = random_lower_string()
    user_db.hashed_password = get_password_hash(password)
    db.add(user_db)
    db.commit()
    other = user_authentication_headers(
        client=client, email=email.upper(), password=password
    )
    assert client.get("/user/totp", headers=other).status_code == 200
    with patch("app.users.send_email") as send:
        r = client.patch(
            "/user",
            headers=h,
            json={"email": new_email, "email_code": code.group(1)},
        )
    assert r.status_code == 200, r.text
    assert r.json()["email"] == new_email
    assert not r.json()["email_verified"]
    assert send.call_args.kwargs["email_to"] == email
    assert new_email in send.call_args.kwargs["html_content"]
    assert client.get("/user/totp", headers=other).status_code == 403
    assert client.get("/user/totp", headers=h).status_code == 200
    # Emails are looked up ignoring case
    found = users.get_user_by_email(session=db, email=new_email.upper())
    assert found is not None and found.id == user_db.id


def test_update_user_me_analytics_consent(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    r = client.get("/user", headers=normal_user_token_headers)
    assert r.status_code == 200
    user_id = r.json()["id"]
    for consent in (True, False):
        r = client.patch(
            "/user",
            headers=normal_user_token_headers,
            json={"analytics_consent": consent},
        )
        assert r.status_code == 200
        assert r.json()["analytics_consent"] is consent
        user_db = db.get(User, uuid.UUID(user_id))
        assert user_db
        db.refresh(user_db)
        assert user_db.analytics_consent is consent


def test_update_password_me(
    client: TestClient, superuser_token_headers: dict[str, str], db: Session
) -> None:
    # Changing it signs out every other session
    r = client.post(
        "/login/access-token",
        data={
            "username": settings.FIRST_SUPERUSER,
            "password": settings.FIRST_SUPERUSER_PASSWORD,
        },
    )
    other = {"Authorization": f"Bearer {r.json()['access_token']}"}
    other_refresh = r.json()["refresh_token"]
    assert client.get("/user/totp", headers=other).status_code == 200
    new_password = random_lower_string()
    data = {
        "current_password": settings.FIRST_SUPERUSER_PASSWORD,
        "new_password": new_password,
    }
    r = client.patch(
        "/user/password",
        headers=superuser_token_headers,
        json=data,
    )
    assert r.status_code == 200
    updated_user = r.json()
    assert updated_user["message"] == "Password updated successfully"
    assert client.get("/user/totp", headers=other).status_code == 403
    r = client.post("/login/refresh", json={"refresh_token": other_refresh})
    assert r.status_code == 401
    r = client.get("/user/totp", headers=superuser_token_headers)
    assert r.status_code == 200
    user_query = select(User).where(User.email == settings.FIRST_SUPERUSER)
    user_db = db.exec(user_query).first()
    assert user_db
    assert user_db.email == settings.FIRST_SUPERUSER
    assert verify_password(new_password, user_db.hashed_password)
    # Revert to the old password to keep consistency in test
    old_data = {
        "current_password": new_password,
        "new_password": settings.FIRST_SUPERUSER_PASSWORD,
    }
    r = client.patch(
        "/user/password",
        headers=superuser_token_headers,
        json=old_data,
    )
    db.refresh(user_db)

    assert r.status_code == 200
    assert verify_password(
        settings.FIRST_SUPERUSER_PASSWORD, user_db.hashed_password
    )


def test_update_password_me_incorrect_password(
    client: TestClient, superuser_token_headers: dict[str, str]
) -> None:
    new_password = random_lower_string()
    data = {"current_password": new_password, "new_password": new_password}
    r = client.patch(
        "/user/password",
        headers=superuser_token_headers,
        json=data,
    )
    assert r.status_code == 400
    updated_user = r.json()
    assert updated_user["detail"] == "Incorrect password"


def test_update_user_me_email_exists(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    username = random_email()
    password = random_lower_string()
    user_in = UserCreate(email=username, password=password)
    user = users.create_user(session=db, user_create=user_in)
    data = {"email": user.email}
    r = client.patch(
        "/user",
        headers=normal_user_token_headers,
        json=data,
    )
    assert r.status_code == 409
    assert r.json()["detail"] == "User with this email already exists"


def test_update_password_me_same_password_error(
    client: TestClient, superuser_token_headers: dict[str, str]
) -> None:
    data = {
        "current_password": settings.FIRST_SUPERUSER_PASSWORD,
        "new_password": settings.FIRST_SUPERUSER_PASSWORD,
    }
    r = client.patch(
        "/user/password",
        headers=superuser_token_headers,
        json=data,
    )
    assert r.status_code == 400
    updated_user = r.json()
    assert (
        updated_user["detail"]
        == "New password cannot be the same as the current one"
    )


def test_register_user(client: TestClient, db: Session) -> None:
    """A user can self-register with email + password and no GitHub account."""
    email = random_email()
    password = random_lower_string()
    full_name = random_lower_string()
    data = {"email": email, "password": password, "full_name": full_name}
    r = client.post(
        "/users/signup",
        json=data,
    )
    assert 200 <= r.status_code < 300
    created = r.json()
    assert created["email"] == email
    # GitHub-less signup: no GitHub username on the public payload
    assert created["github_username"] is None
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None
    assert user.account.github_name is None
    assert verify_password(password, user.hashed_password)


def test_register_user_saves_consent_and_reports_signup(
    client: TestClient, db: Session
) -> None:
    email = random_email()
    data = {
        "email": email,
        "password": random_lower_string(),
        "analytics_consent": True,
    }
    with patch.object(mixpanel.mp, "track") as mp_track:
        r = client.post("/users/signup", json=data)
    assert r.status_code == 200, r.text
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None
    assert user.analytics_consent is True
    mp_track.assert_called_once()
    assert mp_track.call_args.kwargs["event_name"] == "Signed up"
    assert mp_track.call_args.kwargs["properties"] == {"provider": "email"}


def test_register_user_already_exists_error(client: TestClient) -> None:
    password = random_lower_string()
    full_name = random_lower_string()
    data = {
        "email": settings.FIRST_SUPERUSER,
        "password": password,
        "full_name": full_name,
    }
    r = client.post(
        "/users/signup",
        json=data,
    )
    assert r.status_code == 400


def test_github_less_user_cannot_create_project(client: TestClient) -> None:
    """GitHub-less users can sign up but cannot own projects (yet)."""
    email = random_email()
    password = random_lower_string()
    r = client.post(
        "/users/signup",
        json={"email": email, "password": password},
    )
    assert 200 <= r.status_code < 300
    login = client.post(
        "/login/access-token",
        data={"username": email, "password": password},
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    r = client.post(
        "/projects",
        headers=headers,
        json={"name": "ghless-project", "title": "GitHub-less project"},
    )
    assert r.status_code == 403
    assert "GitHub" in r.json()["detail"]


def test_update_user(
    client: TestClient, superuser_token_headers: dict[str, str], db: Session
) -> None:
    username = random_email()
    password = random_lower_string()
    user_in = UserCreate(email=username, password=password)
    user = users.create_user(session=db, user_create=user_in)

    data = {"full_name": "Updated_full_name"}
    r = client.patch(
        f"/users/{user.id}",
        headers=superuser_token_headers,
        json=data,
    )
    assert r.status_code == 200
    updated_user = r.json()

    assert updated_user["full_name"] == "Updated_full_name"

    user_query = select(User).where(User.email == username)
    user_db = db.exec(user_query).first()
    db.refresh(user_db)
    assert user_db
    assert user_db.full_name == "Updated_full_name"


def test_update_user_not_exists(
    client: TestClient, superuser_token_headers: dict[str, str]
) -> None:
    data = {"full_name": "Updated_full_name"}
    r = client.patch(
        f"/users/{uuid.uuid4()}",
        headers=superuser_token_headers,
        json=data,
    )
    assert r.status_code == 404
    assert (
        r.json()["detail"]
        == "A user with this ID does not exist in the system"
    )


def test_update_user_email_exists(
    client: TestClient, superuser_token_headers: dict[str, str], db: Session
) -> None:
    username = random_email()
    password = random_lower_string()
    user_in = UserCreate(email=username, password=password)
    user = users.create_user(session=db, user_create=user_in)
    username2 = random_email()
    password2 = random_lower_string()
    user_in2 = UserCreate(email=username2, password=password2)
    user2 = users.create_user(session=db, user_create=user_in2)
    data = {"email": user2.email}
    r = client.patch(
        f"/users/{user.id}",
        headers=superuser_token_headers,
        json=data,
    )
    assert r.status_code == 409
    assert r.json()["detail"] == "User with this email already exists"


def test_put_user_subscription_admin(
    client: TestClient,
    superuser_token_headers: dict[str, str],
    normal_user_token_headers: dict[str, str],
    db: Session,
) -> None:
    password = random_lower_string()
    user = users.create_user(
        session=db,
        user_create=UserCreate(email=random_email(), password=password),
    )
    assert user.subscription is not None
    user.subscription.processor = "stripe"
    user.subscription.processor_subscription_id = "sub_123"
    db.commit()
    url = f"/users/{user.id}/subscription"
    data = {
        "plan_name": "professional",
        "period_months": 12,
        "price": 0,
        "paid_until": "2030-01-01T05:00:00-05:00",
    }
    # Only superusers can do this
    r = client.put(url, headers=normal_user_token_headers, json=data)
    assert r.status_code == 403
    # A paid plan needs a paid_until or it'd be dropped on next request
    r = client.put(
        url,
        headers=superuser_token_headers,
        json=data | {"price": 10, "paid_until": None},
    )
    assert r.status_code == 422
    # A free plan with a price would be treated as paid
    r = client.put(
        url,
        headers=superuser_token_headers,
        json={"plan_name": "free", "period_months": 1, "price": 5},
    )
    assert r.status_code == 422
    # Aware timestamps are stored as naive UTC, and Stripe refs are kept
    r = client.put(url, headers=superuser_token_headers, json=data)
    assert r.status_code == 200
    resp = r.json()
    assert resp["plan_name"] == "professional"
    assert resp["paid_until"] == "2030-01-01T10:00:00"
    db.refresh(user)
    assert user.subscription is not None
    assert user.subscription.plan_id == 2
    assert user.subscription.period_months == 12
    assert user.subscription.processor_subscription_id == "sub_123"
    assert users.check_user_subscription_active(session=db, user=user)
    # It shows up in the admin user listing
    r = client.get(f"/users/{user.id}", headers=superuser_token_headers)
    assert r.json()["subscription"]["plan_name"] == "professional"
    # Back to free, which doesn't need paid_until
    r = client.put(
        url,
        headers=superuser_token_headers,
        json={"plan_name": "free", "period_months": 1, "price": 0},
    )
    assert r.status_code == 200
    assert r.json()["plan_name"] == "free"
    # A user without a subscription gets one
    db.delete(user.subscription)
    db.commit()
    r = client.put(url, headers=superuser_token_headers, json=data)
    assert r.status_code == 200
    db.refresh(user)
    assert user.subscription is not None
    assert user.subscription.plan_name == "professional"
    # A $0 comp that has lapsed reverts to free like a lapsed paid plan
    r = client.put(
        url,
        headers=superuser_token_headers,
        json=data | {"paid_until": "2020-01-01T00:00:00"},
    )
    assert r.status_code == 200
    user_headers = user_authentication_headers(
        client=client, email=user.email, password=password
    )
    # A $0 comp with no end date runs indefinitely, without asking Stripe
    r = client.put(
        url,
        headers=superuser_token_headers,
        json=data | {"paid_until": None},
    )
    assert r.status_code == 200
    # Old enough that a pending checkout would have been checked
    db.refresh(user)
    assert user.subscription is not None
    user.subscription.created = datetime(2020, 1, 1)
    db.commit()
    with patch("app.stripe.find_customers", side_effect=AssertionError):
        r = client.get("/user", headers=user_headers)
    assert r.status_code == 200
    assert r.json()["subscription"]["plan_name"] == "professional"
    db.refresh(user)
    assert users.check_user_subscription_active(session=db, user=user)
    r = client.put(
        url,
        headers=superuser_token_headers,
        json=data | {"paid_until": "2020-01-01T00:00:00"},
    )
    assert r.status_code == 200
    # Stripe can have several customers with the user's email, and an
    # active subscription under any of them keeps the plan
    customers = [
        SimpleNamespace(id="cus_old", created=1),
        SimpleNamespace(id="cus_new", created=2),
    ]
    period_end = datetime(2031, 1, 1).timestamp()
    stripe_subs = {
        "cus_old": [],
        "cus_new": [
            SimpleNamespace(id="sub_456", current_period_end=period_end)
        ],
    }
    with (
        patch("app.stripe.find_customers", return_value=customers),
        patch(
            "app.stripe.get_customer_subscriptions",
            side_effect=lambda customer_id, status: stripe_subs[customer_id],
        ),
    ):
        r = client.get("/user", headers=user_headers)
    assert r.status_code == 200
    sub = r.json()["subscription"]
    assert sub["plan_name"] == "professional"
    assert sub["paid_until"] == "2031-01-01T00:00:00"
    db.refresh(user)
    assert user.subscription is not None
    assert user.subscription.processor_subscription_id == "sub_456"
    # With no active subscription anywhere, it reverts
    r = client.put(
        url,
        headers=superuser_token_headers,
        json=data | {"paid_until": "2020-01-01T00:00:00"},
    )
    assert r.status_code == 200
    with patch("app.stripe.find_customers", return_value=[]):
        r = client.get("/user", headers=user_headers)
    assert r.status_code == 200
    sub = r.json()["subscription"]
    assert sub["plan_name"] == "free"
    assert sub["price"] == 0
    assert sub["paid_until"] is None
    # Unknown user
    r = client.put(
        f"/users/{uuid.uuid4()}/subscription",
        headers=superuser_token_headers,
        json=data,
    )
    assert r.status_code == 404


def test_delete_user_me(client: TestClient, db: Session) -> None:
    username = random_email()
    password = random_lower_string()
    user_in = UserCreate(email=username, password=password)
    user = users.create_user(session=db, user_create=user_in)
    user_id = user.id
    login_data = {
        "username": username,
        "password": password,
    }
    r = client.post("/login/access-token", data=login_data)
    tokens = r.json()
    a_token = tokens["access_token"]
    headers = {"Authorization": f"Bearer {a_token}"}
    # Calkit's access to their Google account is revoked at Google too
    users.save_google_token(
        session=db,
        user=user,
        google_resp={
            "access_token": "google-access",
            "refresh_token": "google-refresh",
            "expires_in": 3600,
        },
    )
    # A paid plan is canceled first, so they stop being charged, and the
    # account is kept if it can't be, so they can try again
    subscription = db.get(UserSubscription, user_id) or UserSubscription(
        user_id=user_id, period_months=1, price=0, plan_id=0
    )
    subscription.price = 10
    subscription.plan_id = 1
    subscription.paid_until = datetime(2100, 1, 1)
    subscription.processor = "stripe"
    db.add(subscription)
    db.commit()
    subs = [
        SimpleNamespace(id="sub_own", metadata={}),
        SimpleNamespace(id="sub_org", metadata={"org_id": "org"}),
    ]
    with (
        patch(
            "app.stripe.get_user_customers",
            return_value=[SimpleNamespace(id="cus")],
        ),
        patch("app.stripe.get_customer_subscriptions", return_value=subs),
        patch(
            "app.stripe.cancel_subscription", side_effect=RuntimeError("down")
        ),
    ):
        r = client.delete("/user", headers=headers)
    assert r.status_code == 502
    assert db.get(User, user_id) is not None
    with (
        patch(
            "app.stripe.get_user_customers",
            return_value=[SimpleNamespace(id="cus")],
        ),
        patch("app.stripe.get_customer_subscriptions", return_value=subs),
        patch("app.stripe.cancel_subscription") as cancel,
        patch("app.users.requests.post") as revoke,
    ):
        r = client.delete(
            "/user",
            headers=headers,
        )
    cancel.assert_called_once_with("sub_own")
    assert revoke.call_args.kwargs["data"] == {"token": "google-refresh"}
    assert r.status_code == 200
    deleted_user = r.json()
    assert deleted_user["message"] == "User deleted successfully"
    result = db.exec(select(User).where(User.id == user_id)).first()
    assert result is None

    user_query = select(User).where(User.id == user_id)
    user_db = db.execute(user_query).first()
    assert user_db is None


def test_delete_user_me_as_superuser(
    client: TestClient, superuser_token_headers: dict[str, str]
) -> None:
    r = client.delete(
        "/user",
        headers=superuser_token_headers,
    )
    assert r.status_code == 403
    response = r.json()
    assert (
        response["detail"]
        == "Super users are not allowed to delete themselves"
    )


def test_delete_user_super_user(
    client: TestClient, superuser_token_headers: dict[str, str], db: Session
) -> None:
    username = random_email()
    password = random_lower_string()
    user_in = UserCreate(email=username, password=password)
    user = users.create_user(session=db, user_create=user_in)
    user_id = user.id
    r = client.delete(
        f"/users/{user_id}",
        headers=superuser_token_headers,
    )
    assert r.status_code == 200
    deleted_user = r.json()
    assert deleted_user["message"] == "User deleted successfully"
    result = db.exec(select(User).where(User.id == user_id)).first()
    assert result is None


def test_delete_user_not_found(
    client: TestClient, superuser_token_headers: dict[str, str]
) -> None:
    r = client.delete(
        f"/users/{uuid.uuid4()}",
        headers=superuser_token_headers,
    )
    assert r.status_code == 404
    assert r.json()["detail"] == "User not found"


def test_delete_user_current_super_user_error(
    client: TestClient, superuser_token_headers: dict[str, str], db: Session
) -> None:
    super_user = users.get_user_by_email(
        session=db, email=settings.FIRST_SUPERUSER
    )
    assert super_user
    user_id = super_user.id
    r = client.delete(
        f"/users/{user_id}",
        headers=superuser_token_headers,
    )
    assert r.status_code == 403
    assert (
        r.json()["detail"]
        == "Super users are not allowed to delete themselves"
    )


def test_delete_user_without_privileges(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    username = random_email()
    password = random_lower_string()
    user_in = UserCreate(email=username, password=password)
    user = users.create_user(session=db, user_create=user_in)
    r = client.delete(
        f"/users/{user.id}",
        headers=normal_user_token_headers,
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "The user doesn't have enough privileges"


def test_post_user_zotero_auth(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    # Look the user up by ID since earlier tests change the test user's email
    r = client.get("/user", headers=normal_user_token_headers)
    user = db.get(User, uuid.UUID(r.json()["id"]))
    assert user
    request_token = {
        "oauth_token": "request-token",
        "oauth_token_secret": "request-token-secret",
    }
    with patch(
        "app.zotero.fetch_request_token", return_value=request_token
    ) as fetch_request_token:
        r = client.post(
            "/user/zotero-auth/start",
            headers=normal_user_token_headers,
        )
    assert r.status_code == 200
    assert "oauth_token=request-token" in r.json()["authorize_url"]
    assert fetch_request_token.call_args.kwargs["callback_uri"].endswith(
        "/auth/zotero"
    )
    # The request token secret is stashed server-side until the flow finishes
    pending = users.get_external_credential(
        session=db, user=user, provider="zotero", label="pending"
    )
    assert pending is not None
    # A verifier for a different request token must not be accepted
    r = client.post(
        "/user/zotero-auth",
        headers=normal_user_token_headers,
        json={"oauth_token": "other-token", "oauth_verifier": "verifier"},
    )
    assert r.status_code == 400
    # A mismatch must not consume the token, so a flow the user still has open
    # in another tab can finish
    assert (
        users.get_external_credential(
            session=db, user=user, provider="zotero", label="pending"
        )
        is not None
    )
    with patch(
        "app.zotero.fetch_access_token",
        return_value={
            "oauth_token": "access-token",
            "oauth_token_secret": "zotero-api-key",
            "userID": "12345",
            "username": "some-user",
        },
    ):
        r = client.post(
            "/user/zotero-auth",
            headers=normal_user_token_headers,
            json={
                "oauth_token": "request-token",
                "oauth_verifier": "verifier",
            },
        )
    assert r.status_code == 200
    db.refresh(user)
    assert users.get_zotero_api_key(session=db, user=user) == "zotero-api-key"
    credential = users.get_external_credential(
        session=db, user=user, provider="zotero"
    )
    assert credential is not None
    assert credential.provider_account_id == "12345"
    assert credential.metadata_json == {"username": "some-user"}
    # The pending request token is cleaned up once it has been used
    assert (
        users.get_external_credential(
            session=db, user=user, provider="zotero", label="pending"
        )
        is None
    )
    r = client.get(
        "/user/connected-accounts",
        headers=normal_user_token_headers,
    )
    assert r.json()["zotero"]
    r = client.delete(
        "/user/external-credentials/zotero",
        headers=normal_user_token_headers,
    )
    assert r.status_code == 200
    assert (
        users.get_external_credential(session=db, user=user, provider="zotero")
        is None
    )


def test_put_user_overleaf_session(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    from calkit.overleaf import AuthError, WebClient

    r = client.get("/user", headers=normal_user_token_headers)
    user = db.get(User, uuid.UUID(r.json()["id"]))
    assert user
    # Start without any Overleaf credential
    client.delete(
        "/user/external-credentials/overleaf",
        headers=normal_user_token_headers,
    )
    r = client.get("/user/overleaf-session", headers=normal_user_token_headers)
    assert r.status_code == 404

    def put(csrf_token):
        client_cls = type(
            "Client",
            (),
            {"__init__": lambda self, s: None, "csrf_token": csrf_token},
        )
        with patch("app.api.routes.users.WebClient", client_cls):
            return client.put(
                "/user/overleaf-session",
                headers=normal_user_token_headers,
                json={"session": "s3cret"},
            )

    def fail(error):
        def raise_error(self):
            raise error

        return property(raise_error)

    # The session is checked with Overleaf before it's saved
    assert put(fail(AuthError("rejected"))).status_code == 422
    assert put(fail(RuntimeError("offline"))).status_code == 502
    r = client.get("/user/overleaf-session", headers=normal_user_token_headers)
    assert r.status_code == 404
    assert put("tok").status_code == 200
    r = client.get("/user/overleaf-session", headers=normal_user_token_headers)
    assert r.json() == {"session": "s3cret"}
    r = client.get(
        "/user/connected-accounts", headers=normal_user_token_headers
    )
    assert r.json()["overleaf"]
    assert r.json()["overleaf_session"]
    assert not r.json()["overleaf_token"]
    # Without a Git token, syncs use the session, and stored encrypted
    db.refresh(user)
    auth = users.get_overleaf_auth(session=db, user=user)
    assert isinstance(auth, WebClient)
    assert auth.session == "s3cret"
    credential = users.get_overleaf_session_credential(session=db, user=user)
    assert credential is not None
    assert "s3cret" not in credential.secret_payload
    # A Git token takes precedence
    users.save_overleaf_token(
        session=db, user=user, token="olp_token", expires=None
    )
    assert users.get_overleaf_auth(session=db, user=user) == "olp_token"
    r = client.get(
        "/user/connected-accounts", headers=normal_user_token_headers
    )
    assert r.json()["overleaf_token"]
    assert r.json()["overleaf_session"]
    # Disconnecting Overleaf removes both
    r = client.delete(
        "/user/external-credentials/overleaf",
        headers=normal_user_token_headers,
    )
    assert r.status_code == 200
    db.expire_all()
    r = client.get("/user/overleaf-session", headers=normal_user_token_headers)
    assert r.status_code == 404
    with pytest.raises(HTTPException) as e:
        users.get_overleaf_auth(session=db, user=user)
    assert e.value.status_code == 401
    r = client.get(
        "/user/connected-accounts", headers=normal_user_token_headers
    )
    assert not r.json()["overleaf"]
    assert not r.json()["overleaf_token"]
    assert not r.json()["overleaf_session"]


def _github_auth(
    client: TestClient,
    headers: dict[str, str],
    username: str,
    github_id: int | None = None,
) -> Any:
    """Drive POST /user/github-auth with GitHub's responses stubbed out."""

    def api_get(url, *args, **kwargs):
        if "login/oauth/access_token" in url:
            return SimpleNamespace(
                status_code=200, text="access_token=gho_fake&scope="
            )
        if url.endswith("/user"):
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "login": username,
                    "id": github_id or zlib.crc32(username.encode()),
                },
            )
        raise AssertionError(f"unexpected URL: {url}")

    with (
        patch("app.api.routes.users.requests.get", side_effect=api_get),
        patch("app.api.routes.users.users.save_github_token"),
    ):
        return client.post(
            "/user/github-auth",
            headers=headers,
            json={"code": "c", "redirect_uri": "http://localhost/x"},
        )


def test_post_user_github_auth_links_without_renaming(
    client: TestClient, db: Session
) -> None:
    from app.tests import authentication_token_from_email

    suffix = uuid.uuid4().hex[:8]
    # Linking records the GitHub name and nothing else: the account name
    # is what project URLs and object storage paths are keyed by, so it
    # never changes, even when it differs and the GitHub name is free.
    fresh = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"fresh-{suffix}@example.com",
            password="testpassword123",
            account_name=f"fresh{suffix}",
        ),
    )
    headers = authentication_token_from_email(
        client=client, email=fresh.email, db=db
    )
    username = f"GhFresh{suffix}"
    # Only a signed-in session can link one, not a token, which may have
    # leaked, since the GitHub account can then sign in
    r = client.post(
        "/user/tokens",
        headers=headers,
        json={"expires_days": 1, "scope": None},
    )
    assert r.status_code == 200, r.text
    pat = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = _github_auth(client, pat, username)
    assert r.status_code == 403
    db.refresh(fresh)
    assert fresh.account.github_name is None
    r = _github_auth(client, headers, username)
    assert r.status_code == 200, r.text
    db.refresh(fresh)
    assert fresh.account.github_name == username
    assert fresh.account.name == f"fresh{suffix}"
    # Reauthorizing with the same identity is fine and changes nothing.
    r = _github_auth(client, headers, username)
    assert r.status_code == 200, r.text
    db.refresh(fresh)
    assert fresh.account.name == f"fresh{suffix}"
    # A different GitHub identity can't replace the one already linked.
    r = _github_auth(client, headers, f"ghother{suffix}")
    assert r.status_code == 400
    # And one that belongs to another account is refused outright.
    other = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"other-{suffix}@example.com",
            password="testpassword123",
            account_name=f"other{suffix}",
        ),
    )
    other_headers = authentication_token_from_email(
        client=client, email=other.email, db=db
    )
    r = _github_auth(client, other_headers, username)
    assert r.status_code == 409
    # The same one can, once it's been renamed, but still isn't another's
    github_id = zlib.crc32(username.encode())
    r = _github_auth(client, headers, f"{username}-new", github_id)
    assert r.status_code == 200, r.text
    db.refresh(fresh)
    assert fresh.account.github_name == f"{username}-new"
    assert fresh.account.github_id == github_id
    r = _github_auth(client, other_headers, f"{username}-newer", github_id)
    assert r.status_code == 409


def test_email_verification(client: TestClient, db: Session) -> None:
    from datetime import timedelta

    from app.core import utcnow
    from app.models import UserDailyCount
    from app.security import (
        generate_email_verification_token,
        generate_password_reset_token,
    )
    from app.tests import authentication_token_from_email

    suffix = uuid.uuid4().hex[:8]
    user = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"verify-{suffix}@example.com",
            password="testpassword123",
            account_name=f"verify{suffix}",
        ),
    )
    headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )
    base = "/user/email-verification"
    # A password signup starts out unverified
    r = client.get("/user", headers=headers)
    assert r.json()["email_verified"] is False
    # Nothing to confirm before a code has been sent
    r = client.post(
        f"{base}/confirm", json={"code": "123456"}, headers=headers
    )
    assert r.status_code == 400
    sent: list[dict] = []
    with (
        patch(
            "app.api.routes.users.send_email",
            side_effect=lambda **kw: sent.append(kw),
        ),
        patch("app.config.settings.SMTP_HOST", "smtp.example.com"),
        patch("app.config.settings.EMAILS_FROM_EMAIL", "noreply@example.com"),
    ):
        r = client.post(base, headers=headers)
        assert r.status_code == 200, r.text
        assert len(sent) == 1
        assert sent[0]["email_to"] == user.email
        # The message carries the code and a link with a token
        code = sent[0]["subject"].split()[-1]
        assert len(code) == 6 and code.isdigit()
        assert code in sent[0]["html_content"]
        assert "/verify-email?token=" in sent[0]["html_content"]
        # Only the hash is stored
        db.refresh(user)
        assert user.email_verification is not None
        assert code not in user.email_verification.code_hash
        # Asking again right away is refused
        r = client.post(base, headers=headers)
        assert r.status_code == 429
    # A wrong code doesn't verify, and is counted
    wrong = "000000" if code != "000000" else "111111"
    r = client.post(f"{base}/confirm", json={"code": wrong}, headers=headers)
    assert r.status_code == 400
    db.refresh(user)
    assert user.email_verification is not None
    assert user.email_verification.attempts == 1
    assert user.email_verified is False
    # A malformed code is rejected before it counts
    r = client.post(f"{base}/confirm", json={"code": "12"}, headers=headers)
    assert r.status_code == 422
    # The right code verifies and comes back on the user
    r = client.post(f"{base}/confirm", json={"code": code}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["email_verified"] is True
    db.refresh(user)
    assert user.email_verified_at is not None
    assert user.email_verification is None
    # Once verified there's nothing more to send
    r = client.post(base, headers=headers)
    assert r.status_code == 400
    # An expired code isn't accepted, but is kept, so asking for another
    # still waits a minute
    user.email_verified_at = None
    db.add(user)
    db.commit()
    code, _ = users.create_email_verification(session=db, user=user)
    assert user.email_verification is not None
    user.email_verification.expires = utcnow() - timedelta(minutes=1)
    db.add(user.email_verification)
    db.commit()
    r = client.post(f"{base}/confirm", json={"code": code}, headers=headers)
    assert r.status_code == 400
    assert "expired" in r.json()["detail"]
    db.refresh(user)
    assert user.email_verification is not None
    with pytest.raises(HTTPException) as e:
        users.create_email_verification(session=db, user=user)
    assert e.value.status_code == 429

    def send_later() -> str:
        assert user.email_verification is not None
        user.email_verification.created -= timedelta(minutes=2)
        db.add(user.email_verification)
        db.commit()
        code, _ = users.create_email_verification(session=db, user=user)
        return code

    # Too many wrong guesses stops the code working, and the wait to ask
    # for another still applies
    code = send_later()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(users.EMAIL_VERIFICATION_MAX_ATTEMPTS):
        r = client.post(
            f"{base}/confirm", json={"code": wrong}, headers=headers
        )
        assert r.status_code == 400
    r = client.post(f"{base}/confirm", json={"code": code}, headers=headers)
    assert r.status_code == 400
    assert "Too many" in r.json()["detail"]
    db.refresh(user)
    assert user.email_verification is not None
    assert user.email_verification.attempts == 5
    with pytest.raises(HTTPException) as e:
        users.create_email_verification(session=db, user=user)
    assert e.value.status_code == 429
    # Wrong codes are limited per day across new codes, even the right one
    # being refused past that, as are codes sent
    statuses: list[int] = []
    while 429 not in statuses:
        code = send_later()
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(users.EMAIL_VERIFICATION_MAX_ATTEMPTS):
            r = client.post(
                f"{base}/confirm", json={"code": wrong}, headers=headers
            )
            statuses.append(r.status_code)
            if r.status_code == 429:
                break
    assert "today" in r.json()["detail"]
    wrong_today = db.exec(
        select(UserDailyCount)
        .where(UserDailyCount.user_id == user.id)
        .where(UserDailyCount.kind == "wrong-emailed-codes")
    ).one()
    db.refresh(wrong_today)
    assert wrong_today.count == users.WRONG_EMAILED_CODES_PER_DAY
    code = send_later()
    r = client.post(f"{base}/confirm", json={"code": code}, headers=headers)
    assert r.status_code == 429
    with pytest.raises(HTTPException) as e:
        for _ in range(users.EMAILED_CODES_PER_DAY):
            send_later()
    assert e.value.status_code == 429
    assert "today" in e.value.detail
    # Both start over the next day
    for count in db.exec(
        select(UserDailyCount).where(UserDailyCount.user_id == user.id)
    ).all():
        count.day -= timedelta(days=1)
        db.add(count)
    db.commit()
    code = send_later()
    r = client.post(f"{base}/confirm", json={"code": code}, headers=headers)
    assert r.status_code == 200, r.text
    user.email_verified_at = None
    db.add(user)
    db.commit()
    # The link in the email verifies without being logged in, but only a
    # verification token for the address the user still has
    verify_url = "/verify-email"
    r = client.post(
        verify_url,
        json={
            "token": generate_password_reset_token(
                user.email, user.hashed_password
            )
        },
    )
    assert r.status_code == 400
    stale = generate_email_verification_token(
        user_id=user.id, email=f"old-{suffix}@example.com"
    )
    r = client.post(verify_url, json={"token": stale})
    assert r.status_code == 400
    r = client.post(verify_url, json={"token": "not-a-token"})
    assert r.status_code == 400
    token = generate_email_verification_token(
        user_id=user.id, email=user.email
    )
    # Nor is the link's token a login, even where DVC's scoped ones work
    r = client.post(
        f"/projects/verify{suffix}/p/dvc/files/md5/ab/cdef",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 403
    assert r.json()["detail"] == "Invalid token"
    r = client.post(verify_url, json={"token": token})
    assert r.status_code == 200, r.text
    db.refresh(user)
    assert user.email_verified is True
    r = client.get("/user", headers=headers)
    assert r.json()["email_verified"] is True


def test_onboarding_flags_round_trip(
    client: TestClient, db: Session, normal_user_token_headers: dict[str, str]
) -> None:
    """Account and project flags are set, listed, and cleared separately."""
    from app.models import Project
    from app.tests import authentication_token_from_email, create_random_user

    base = "/user/onboarding-flags"
    # Start from a known state, since the normal user is shared by tests.
    for step in ["cli", "editor", "dismissed"]:
        client.delete(
            base, headers=normal_user_token_headers, params={"step": step}
        )
    response = client.get(base, headers=normal_user_token_headers)
    assert response.status_code == 200
    assert response.json()["account"] == []
    # An account-level flag lands under "account", not under a project.
    response = client.put(
        base, headers=normal_user_token_headers, json={"step": "cli"}
    )
    assert response.status_code == 200
    body = client.get(base, headers=normal_user_token_headers).json()
    assert body["account"] == ["cli"]
    # Setting the same flag twice is a no-op rather than a duplicate.
    response = client.put(
        base, headers=normal_user_token_headers, json={"step": "cli"}
    )
    assert response.status_code == 200
    body = client.get(base, headers=normal_user_token_headers).json()
    assert body["account"] == ["cli"]
    # A project the user can read takes flags keyed by its ID.
    owner = create_random_user(db)
    project = Project(
        name=f"onboarding-{uuid.uuid4().hex[:8]}",
        title="Onboarding flags project",
        git_repo_url=f"https://github.com/someone/onboarding-{uuid.uuid4().hex[:8]}",
        owner_account_id=owner.account.id,
        owner_account=owner.account,
        is_public=True,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    response = client.put(
        base,
        headers=normal_user_token_headers,
        json={"step": "editor", "project_id": str(project.id)},
    )
    assert response.status_code == 200
    body = client.get(base, headers=normal_user_token_headers).json()
    assert body["projects"][str(project.id)] == ["editor"]
    # The owner's first project is named, for tips that belong only there;
    # this user doesn't own it, so it isn't theirs
    owner_headers = authentication_token_from_email(
        client=client, email=owner.email, db=db
    )
    owner_body = client.get(base, headers=owner_headers).json()
    assert owner_body["first_project_id"] == str(project.id)
    assert body.get("first_project_id") != str(project.id)
    # The account list is untouched by a project-scoped flag.
    assert body["account"] == ["cli"]
    # Two requests for the same flag at once (a double-click) both pass the
    # existence check; the unique constraint settles it and the loser still
    # gets a 200. Simulated by blinding the check so the insert collides.
    import sqlalchemy

    import app.api.routes.users as users_routes
    from app.models import UserOnboardingFlag

    real_select = users_routes.select

    def blind_select(*args):
        stmt = real_select(*args)
        if args and args[0] is UserOnboardingFlag:
            return stmt.where(sqlalchemy.false())
        return stmt

    with patch.object(users_routes, "select", blind_select):
        response = client.put(
            base,
            headers=normal_user_token_headers,
            json={"step": "editor", "project_id": str(project.id)},
        )
    assert response.status_code == 200, response.text
    body = client.get(base, headers=normal_user_token_headers).json()
    assert body["projects"][str(project.id)] == ["editor"]
    # Deleting is scoped the same way: the project flag survives clearing
    # the account one.
    client.delete(
        base, headers=normal_user_token_headers, params={"step": "cli"}
    )
    body = client.get(base, headers=normal_user_token_headers).json()
    assert body["account"] == []
    assert body["projects"][str(project.id)] == ["editor"]
    client.delete(
        base,
        headers=normal_user_token_headers,
        params={"step": "editor", "project_id": str(project.id)},
    )
    body = client.get(base, headers=normal_user_token_headers).json()
    assert body["projects"].get(str(project.id), []) == []
    # A project that doesn't exist can't be flagged.
    response = client.put(
        base,
        headers=normal_user_token_headers,
        json={"step": "editor", "project_id": str(uuid.uuid4())},
    )
    assert response.status_code == 404
    # Neither can a private project the user has no access to.
    private = Project(
        name=f"private-{uuid.uuid4().hex[:8]}",
        title="Private project",
        git_repo_url=f"https://github.com/someone/private-{uuid.uuid4().hex[:8]}",
        owner_account_id=owner.account.id,
        owner_account=owner.account,
        is_public=False,
    )
    db.add(private)
    db.commit()
    db.refresh(private)
    response = client.put(
        base,
        headers=normal_user_token_headers,
        json={"step": "editor", "project_id": str(private.id)},
    )
    assert response.status_code == 403
    # Resetting clears everything at once, account and project alike.
    client.put(base, headers=normal_user_token_headers, json={"step": "cli"})
    client.put(
        base,
        headers=normal_user_token_headers,
        json={"step": "editor", "project_id": str(project.id)},
    )
    response = client.delete(base, headers=normal_user_token_headers)
    assert response.status_code == 200
    body = client.get(base, headers=normal_user_token_headers).json()
    assert body["account"] == []
    assert body["projects"] == {}
    # Resetting again is harmless rather than an error.
    assert (
        client.delete(base, headers=normal_user_token_headers)
    ).status_code == 200
    # Flags require a session at all.
    assert client.get(base).status_code == 401
    assert client.delete(base).status_code == 401


def test_read_users_search_and_sort(
    client: TestClient, db: Session, superuser_token_headers: dict[str, str]
) -> None:
    """Superusers can find a user and order the list by signup time."""
    from app import users as users_mod

    url = "/users"
    marker = uuid.uuid4().hex[:8]
    first = users_mod.create_user(
        session=db,
        user_create=UserCreate(
            email=f"alpha-{marker}@example.com",
            password="testpassword123",
            full_name=f"Alpha {marker}",
            github_username=f"alphagh{marker}",
        ),
    )
    second = users_mod.create_user(
        session=db,
        user_create=UserCreate(
            email=f"beta-{marker}@example.com",
            password="testpassword123",
            full_name=f"Beta {marker}",
        ),
    )
    # Every user carries when they signed up, which is what sorting uses.
    assert first.created is not None
    # Searching matches email...
    body = client.get(
        url, headers=superuser_token_headers, params={"search_for": marker}
    ).json()
    assert body["count"] == 2
    assert {u["email"] for u in body["data"]} == {first.email, second.email}
    # ...full name, and GitHub username, which lives on the account.
    for term, expected in [
        (f"Alpha {marker}", {first.email}),
        (f"alphagh{marker}", {first.email}),
    ]:
        body = client.get(
            url, headers=superuser_token_headers, params={"search_for": term}
        ).json()
        assert {u["email"] for u in body["data"]} == expected
    # Newest first by default; flipping the direction reverses it.
    body = client.get(
        url,
        headers=superuser_token_headers,
        params={"search_for": marker, "sort_by": "created"},
    ).json()
    assert [u["email"] for u in body["data"]] == [second.email, first.email]
    body = client.get(
        url,
        headers=superuser_token_headers,
        params={
            "search_for": marker,
            "sort_by": "created",
            "descending": False,
        },
    ).json()
    assert [u["email"] for u in body["data"]] == [first.email, second.email]
    # Sorting by email is available too, and the count reflects the search
    # rather than the whole table.
    body = client.get(
        url,
        headers=superuser_token_headers,
        params={
            "search_for": marker,
            "sort_by": "email",
            "descending": False,
        },
    ).json()
    assert [u["email"] for u in body["data"]] == [first.email, second.email]
    assert body["count"] == 2
    # A search matching nothing is an empty list, not an error.
    body = client.get(
        url,
        headers=superuser_token_headers,
        params={"search_for": "no-such-user-anywhere"},
    ).json()
    assert body["count"] == 0
    assert body["data"] == []
    # LIKE's wildcards in the search are characters to find, not patterns:
    # "a_pha" would otherwise match "alpha", and "%" everything.
    for term in [f"a_pha-{marker}", f"alpha%{marker}", f"{marker}\\"]:
        body = client.get(
            url, headers=superuser_token_headers, params={"search_for": term}
        ).json()
        assert body["count"] == 0, term
        assert body["data"] == []


def test_get_user_github_repos_excludes_collaborations(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    """Only repos a project can actually be created for, newest first."""
    url = "/user/github/repos"
    calls = []

    def fake_get(request_url, headers=None, params=None):
        calls.append(params)
        # Two full pages then a short one, so pagination has to stop on its
        # own rather than running to the cap.
        page = params["page"]
        count = params["per_page"] if page < 3 else 2
        return SimpleNamespace(
            status_code=200,
            json=lambda: [
                {"full_name": f"owner/repo-{page}-{i}"} for i in range(count)
            ],
            text="",
        )

    with (
        patch(
            "app.api.routes.users.users.get_github_token",
            return_value="gh-token",
        ),
        patch("app.api.routes.users.requests.get", side_effect=fake_get),
    ):
        resp = client.get(url, headers=normal_user_token_headers)
    assert resp.status_code == 200
    # A repo you only collaborate on can't have a project created for it, so
    # asking GitHub for those would offer choices that fail.
    assert calls[0]["affiliation"] == "owner,organization_member"
    # GitHub sorts by full_name unless told otherwise, which buries whatever
    # the user has been working on.
    assert calls[0]["sort"] == "updated"
    # Paged through, and stopped at the short page rather than the cap.
    assert len(calls) == 3
    assert len(resp.json()) == 100 + 100 + 2
    # An explicit page asks for exactly that page.
    with (
        patch(
            "app.api.routes.users.users.get_github_token",
            return_value="gh-token",
        ),
        patch("app.api.routes.users.requests.get", side_effect=fake_get),
    ):
        resp = client.get(
            url, headers=normal_user_token_headers, params={"page": 2}
        )
    assert resp.status_code == 200
    assert calls[-1]["page"] == 2


def test_get_user_github_repos_search(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    """A search term goes to GitHub search, scoped to the user and their orgs."""
    from types import SimpleNamespace
    from unittest.mock import patch

    calls: list[tuple[str, dict]] = []

    def fake_get(url, headers=None, params=None):
        calls.append((url, dict(params or {})))
        if url.endswith("/user/orgs"):
            return SimpleNamespace(
                status_code=200, json=lambda: [{"login": "calkit"}]
            )
        assert url.endswith("/search/repositories")
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "items": [
                    {"full_name": "me/boundary-layer-turbulence-modeling"}
                ]
            },
        )

    with (
        patch("app.api.routes.users.requests.get", side_effect=fake_get),
        patch("app.api.routes.users.users.get_github_token", return_value="t"),
    ):
        resp = client.get(
            "/user/github/repos",
            params={"search": "  boundary   layer "},
            headers=normal_user_token_headers,
        )
    assert resp.status_code == 200, resp.text
    assert (
        resp.json()[0]["full_name"] == "me/boundary-layer-turbulence-modeling"
    )
    search_call = next(
        c for c in calls if c[0].endswith("/search/repositories")
    )
    q = search_call[1]["q"]
    assert q.startswith("boundary layer in:name user:")
    assert "org:calkit" in q
    assert search_call[1]["sort"] == "updated"


def test_create_user_derived_account_name_gets_suffix(db: Session) -> None:
    from app import users
    from app.models import UserCreate

    tag = uuid.uuid4().hex[:8]
    first = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"same-{tag}@one.example", password="password123"
        ),
    )
    second = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"same-{tag}@two.example", password="password123"
        ),
    )
    assert first.account.name == f"same-{tag}"
    assert second.account.name == f"same-{tag}-2"
    # A name the user picked is theirs to get wrong
    with pytest.raises(HTTPException) as excinfo:
        users.create_user(
            session=db,
            user_create=UserCreate(
                email=f"other-{tag}@three.example",
                password="password123",
                account_name=f"same-{tag}",
            ),
        )
    assert excinfo.value.status_code == 422


def test_totp(
    client: TestClient, db: Session, normal_user_token_headers: dict[str, str]
) -> None:
    import re
    import time
    from datetime import timedelta

    import jwt
    from sqlmodel import col

    from app.core import utcnow
    from app.main import app
    from app.models import UserDailyCount, UserTOTP
    from app.security import (
        TOTP_PERIOD_SECONDS,
        get_totp_code,
        match_totp_step,
    )
    from app.tests import authentication_token_from_email

    # RFC 6238's SHA-1 test vector, whose 8-digit code is 94287082
    rfc_secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert get_totp_code(rfc_secret, 59 // TOTP_PERIOD_SECONDS) == "287082"
    assert match_totp_step(rfc_secret, "287 082", now=59) == 1
    assert match_totp_step(rfc_secret, "287082", now=59 + 90) is None
    # A client of its own, since it keeps the second factor cookie
    client = TestClient(app)
    h = normal_user_token_headers
    user = db.get(User, uuid.UUID(client.get("/user", headers=h).json()["id"]))
    assert user is not None
    existing = db.get(UserTOTP, user.id)
    if existing is not None:
        db.delete(existing)
        db.commit()

    def reset_counts() -> None:
        for row in db.exec(
            select(UserDailyCount).where(UserDailyCount.user_id == user.id)
        ).all():
            db.delete(row)
        db.commit()

    def allow_reuse() -> None:
        # So a code that worked can be entered again
        db.expire_all()
        totp = db.get(UserTOTP, user.id)
        assert totp is not None
        totp.last_used_step = None
        db.add(totp)
        db.commit()

    reset_counts()
    # The setup code is emailed, so the address has to be the user's
    user.email_verified_at = None
    db.add(user)
    db.commit()
    with patch("app.users.send_email"):
        assert client.post("/user/totp", headers=h).status_code == 403
    user.email_verified_at = utcnow()
    db.add(user)
    db.commit()
    assert client.get("/user/totp", headers=h).json() == {
        "enabled": False,
        "verified": False,
        "verified_until": None,
    }
    # Tokens made for scripts can't manage it, since they can leak
    r = client.post(
        "/user/tokens",
        headers=h,
        json={"expires_days": 1, "scope": None},
    )
    pat = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert client.get("/user/totp", headers=pat).status_code == 403
    assert client.post("/user/totp", headers=pat).status_code == 403
    # Nor can they make more of themselves, though they can make ones
    # scoped to DVC, as the CLI does
    r = client.post(
        "/user/tokens", headers=pat, json={"expires_days": 1, "scope": None}
    )
    assert r.status_code == 403
    r = client.post(
        "/user/tokens", headers=pat, json={"expires_days": 1, "scope": "dvc"}
    )
    assert r.status_code == 200, r.text
    # Nor can scoped ones do anything outside their scope
    dvc = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = client.get("/user", headers=dvc)
    assert r.status_code == 403 and r.json()["detail"] == "Invalid token scope"
    # Setting up emails a code, which confirming takes along with one from
    # the app, so a leaked credential alone can't add an attacker's app
    with patch("app.users.send_email") as send:
        r = client.post("/user/totp", headers=h)
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    assert r.json()["otpauth_uri"].startswith("otpauth://totp/Calkit")
    email_code = re.search(r"(\d{6})$", send.call_args.kwargs["subject"])
    assert email_code is not None
    email_code = email_code.group(1)
    assert send.call_args.kwargs["email_to"] == user.email
    # Starting again right away carries on with the same setup, without
    # emailing another code, but only in the same session, so another one
    # can't see the secret or finish it
    with patch("app.users.send_email") as send:
        r = client.post("/user/totp", headers=h)
    assert r.status_code == 200 and r.json()["secret"] == secret
    send.assert_not_called()
    other = authentication_token_from_email(
        client=client, email=user.email, db=db
    )
    with patch("app.users.send_email") as send:
        r = client.post("/user/totp", headers=other)
    assert r.status_code == 409
    assert "secret" not in r.json()
    send.assert_not_called()
    step = int(time.time() // TOTP_PERIOD_SECONDS)
    code = get_totp_code(secret, step)
    r = client.post(
        "/user/totp/confirm",
        headers=other,
        json={"code": code, "email_code": email_code},
    )
    assert r.status_code == 409
    r = client.post(
        "/user/totp/confirm",
        headers=h,
        json={"code": code, "email_code": "000000"},
    )
    assert r.status_code == 400
    r = client.post(
        "/user/totp/confirm",
        headers=h,
        json={"code": "000000", "email_code": email_code},
    )
    assert r.status_code == 400
    r = client.post(
        "/user/totp/confirm",
        headers=h,
        json={"code": code, "email_code": email_code},
    )
    assert r.status_code == 200, r.text
    assert r.json()["enabled"] and r.json()["verified"]
    assert r.json()["verified_until"]
    # Proof of entering it goes in a cookie scripts on the page can't read
    cookie = r.headers["set-cookie"]
    for attribute in [
        "HttpOnly",
        "SameSite=strict",
        "Path=/",
        "Max-Age=43200",
    ]:
        assert attribute in cookie
    token = r.cookies[users.SECOND_FACTOR_COOKIE]
    # Only the session holding it counts as having entered a code
    assert client.get("/user/totp", headers=h).json()["verified"]
    assert not client.get("/user/totp", headers=other).json()["verified"]
    client.cookies.clear()
    assert not client.get("/user/totp", headers=h).json()["verified"]
    client.cookies.set(users.SECOND_FACTOR_COOKIE, token)
    assert client.get("/user/totp", headers=h).json()["verified"]
    with patch("app.users.send_email"):
        assert client.post("/user/totp", headers=h).status_code == 409
    # A code can't be used twice
    r = client.post("/user/totp/verify", headers=h, json={"code": code})
    assert r.status_code == 400
    # Proof expires, and entering a fresh code gives a new one
    session_id = uuid.UUID(
        jwt.decode(
            h["Authorization"].split()[1],
            settings.SECRET_KEY,
            algorithms=["HS256"],
        )["sid"]
    )
    expired = users.security_create_second_factor_token(
        user.id, session_id, timedelta(seconds=-1)
    )
    client.cookies.set(users.SECOND_FACTOR_COOKIE, expired)
    r = client.get("/user/totp", headers=h)
    assert not r.json()["verified"]
    r = client.post(
        "/user/totp/verify",
        headers=h,
        json={"code": get_totp_code(secret, step + 1)},
    )
    assert r.json()["verified"]
    assert r.cookies[users.SECOND_FACTOR_COOKIE] != expired
    # Wrong codes are limited per day for the sign-in entering them, even
    # for right ones after, and the user hears about it
    reset_counts()
    right = get_totp_code(secret, step)
    verify = "/user/totp/verify"
    with patch("app.users.send_email") as send:
        for _ in range(users.TOTP_MAX_FAILED_ATTEMPTS):
            r = client.post(verify, headers=h, json={"code": "000000"})
            assert r.status_code == 400
    send.assert_called_once()
    assert send.call_args.kwargs["email_to"] == user.email
    allow_reuse()
    r = client.post(verify, headers=h, json={"code": right})
    assert r.status_code == 429
    # That only locks that sign-in, so a stolen one can't lock out the owner
    r = client.post(verify, headers=other, json={"code": right})
    assert r.status_code == 200, r.text
    # And for the account, so signing in again doesn't give more guesses
    count = db.exec(
        select(UserDailyCount)
        .where(UserDailyCount.user_id == user.id)
        .where(UserDailyCount.kind == "wrong-totp-codes")
    ).one()
    assert count.count == users.TOTP_MAX_FAILED_ATTEMPTS
    count.count = users.WRONG_TOTP_CODES_PER_DAY - 1
    db.add(count)
    db.commit()
    fresh = authentication_token_from_email(
        client=client, email=user.email, db=db
    )
    with patch("app.users.send_email") as send:
        r = client.post(verify, headers=fresh, json={"code": "000000"})
    assert r.status_code == 400
    send.assert_called_once()
    allow_reuse()
    for headers in [
        other,
        authentication_token_from_email(
            client=client, email=user.email, db=db
        ),
    ]:
        r = client.post(verify, headers=headers, json={"code": right})
        assert r.status_code == 429
        assert "tomorrow" in r.json()["detail"]
    # Counts start over the next day, and a right code clears its sign-in's
    # and other sign-ins' old ones
    db.expire_all()
    for row in db.exec(
        select(UserDailyCount).where(UserDailyCount.user_id == user.id)
    ).all():
        row.day -= timedelta(days=1)
        db.add(row)
    db.commit()
    allow_reuse()
    r = client.post(verify, headers=h, json={"code": right})
    assert r.status_code == 200, r.text
    db.expire_all()
    left = db.exec(
        select(UserDailyCount)
        .where(UserDailyCount.user_id == user.id)
        .where(col(UserDailyCount.kind).startswith("totp:"))
    ).all()
    assert left == []
    totp = db.get(UserTOTP, user.id)
    assert totp is not None
    allow_reuse()
    encrypted_secret = totp.secret
    # Turning it off takes a current code, signs out every other session, and
    # proof from before it was set up again doesn't count afterwards
    r = client.request(
        "DELETE", "/user/totp", headers=h, json={"code": "000000"}
    )
    assert r.status_code == 400
    assert client.get("/user/totp", headers=other).status_code == 200
    r = client.request(
        "DELETE",
        "/user/totp",
        headers=h,
        json={"code": get_totp_code(secret, step)},
    )
    assert r.json()["enabled"] is False
    assert client.get("/user/totp", headers=other).status_code == 403
    db.expunge(totp)
    db.add(
        UserTOTP(
            user_id=user.id,
            secret=encrypted_secret,
            confirmed_at=utcnow() + timedelta(seconds=5),
        )
    )
    db.commit()
    client.cookies.set(users.SECOND_FACTOR_COOKIE, token)
    assert not client.get("/user/totp", headers=h).json()["verified"]
    db.delete(db.get(UserTOTP, user.id))
    db.commit()


def test_pat_hashing(
    client: TestClient, db: Session, normal_user_token_headers: dict[str, str]
) -> None:
    import secrets
    from datetime import timedelta

    from app.core import utcnow
    from app.models import UserToken
    from app.security import get_password_hash

    h = normal_user_token_headers
    user_id = uuid.UUID(client.get("/user", headers=h).json()["id"])
    # New tokens are stored with a fast hash and work
    r = client.post(
        "/user/tokens",
        headers=h,
        json={"expires_days": 1, "scope": None, "description": "new"},
    )
    assert r.status_code == 200, r.text
    new_token = r.json()["access_token"]
    stored = db.get(UserToken, uuid.UUID(r.json()["id"]))
    assert stored is not None and len(stored.hashed_verifier or "") == 64
    auth = {"Authorization": f"Bearer {new_token}"}
    assert client.get("/user", headers=auth).status_code == 200
    # Tokens from before still work, and are rehashed on first use
    selector = secrets.token_hex(8)
    verifier = secrets.token_hex(24)
    old = UserToken(
        user_id=user_id,
        expires=utcnow() + timedelta(days=1),
        is_active=True,
        selector=selector,
        hashed_verifier=get_password_hash(verifier),
    )
    db.add(old)
    db.commit()
    auth = {"Authorization": f"Bearer ckp_{selector}{verifier}"}
    assert client.get("/user", headers=auth).status_code == 200
    db.refresh(old)
    assert len(old.hashed_verifier or "") == 64
    assert client.get("/user", headers=auth).status_code == 200
    # A wrong secret doesn't
    bad = {"Authorization": f"Bearer ckp_{selector}{secrets.token_hex(24)}"}
    assert client.get("/user", headers=bad).status_code == 403


def test_user_token_credentials(client: TestClient, db: Session) -> None:
    import secrets
    from datetime import timedelta

    from app.core import utcnow
    from app.models import Machine, UserToken
    from app.security import hash_token_verifier

    password = random_lower_string()
    user = users.create_user(
        session=db,
        user_create=UserCreate(email=random_email(), password=password),
    )
    h = user_authentication_headers(
        client=client, email=user.email, password=password
    )
    r = client.post(
        "/user/tokens", headers=h, json={"expires_days": 1, "scope": None}
    )
    assert r.status_code == 200, r.text
    pat = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = client.post(
        "/user/tokens", headers=pat, json={"expires_days": 1, "scope": "dvc"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["machine_id"] is None
    dvc_id = r.json()["id"]
    # A token can turn one off, but turning it back on takes a signed-in
    # session, since it may have been turned off for leaking
    r = client.patch(
        f"/user/tokens/{dvc_id}", headers=pat, json={"is_active": False}
    )
    assert r.status_code == 200, r.text
    assert r.json()["is_active"] is False
    r = client.patch(
        f"/user/tokens/{dvc_id}", headers=pat, json={"is_active": True}
    )
    assert r.status_code == 403
    r = client.patch(
        f"/user/tokens/{dvc_id}", headers=h, json={"is_active": True}
    )
    assert r.status_code == 200, r.text
    assert r.json()["is_active"] is True
    # One made with a machine's CLI token is the machine's too, so revoking
    # the machine turns it off, and a machine's tokens can't be turned back
    # on
    machine = Machine(
        user_id=user.id,
        name="tokens",
        selector=uuid.uuid4().hex,
        hashed_verifier=uuid.uuid4().hex,
    )
    db.add(machine)
    db.commit()
    selector = secrets.token_hex(8)
    verifier = secrets.token_hex(24)
    db.add(
        UserToken(
            user_id=user.id,
            expires=utcnow() + timedelta(days=1),
            is_active=True,
            selector=selector,
            hashed_verifier=hash_token_verifier(verifier),
            machine_id=machine.id,
        )
    )
    db.commit()
    cli = {"Authorization": f"Bearer ckp_{selector}{verifier}"}
    r = client.post(
        "/user/tokens", headers=cli, json={"expires_days": 365, "scope": "dvc"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["machine_id"] == str(machine.id)
    machine_dvc_id = r.json()["id"]
    r = client.patch(
        f"/user/tokens/{machine_dvc_id}", headers=h, json={"is_active": False}
    )
    assert r.status_code == 200, r.text
    r = client.patch(
        f"/user/tokens/{machine_dvc_id}", headers=h, json={"is_active": True}
    )
    assert r.status_code == 409


def test_end_other_sessions(
    client: TestClient, db: Session, superuser_token_headers: dict[str, str]
) -> None:
    from app.models import RefreshToken

    password = random_lower_string()
    user = users.create_user(
        session=db,
        user_create=UserCreate(email=random_email(), password=password),
    )

    def sign_in() -> dict[str, str]:
        return user_authentication_headers(
            client=client, email=user.email, password=password
        )

    def is_live(headers: dict[str, str]) -> bool:
        return client.get("/user/totp", headers=headers).status_code == 200

    # Signing out of other sessions keeps this one
    this, other, another = sign_in(), sign_in(), sign_in()
    r = client.post(
        "/user/tokens", headers=this, json={"expires_days": 1, "scope": None}
    )
    pat = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = client.post("/user/sessions/end-others", headers=pat)
    assert r.status_code == 403
    assert is_live(other)
    # Along with CLI logins authorized but not yet picked up, since one of
    # the sessions ending may have authorized them
    r = client.post("/login/device")
    device_code = r.json()["device_code"]
    r = client.post(
        "/login/device/authorize",
        headers=other,
        json={"device_code": device_code},
    )
    assert r.status_code == 200, r.text
    r = client.post("/user/sessions/end-others", headers=this)
    assert r.status_code == 200, r.text
    assert is_live(this)
    assert not is_live(other) and not is_live(another)
    r = client.post("/login/device/token", json={"device_code": device_code})
    assert r.status_code == 404
    # Deactivating a user signs them out everywhere
    r = client.patch(
        f"/users/{user.id}",
        headers=superuser_token_headers,
        json={"is_active": False},
    )
    assert r.status_code == 200, r.text
    live = db.exec(
        select(RefreshToken)
        .where(RefreshToken.user_id == user.id)
        .where(RefreshToken.is_active)
    ).all()
    assert live == []


def test_user_google_presentations(
    client: TestClient, normal_user_token_headers: dict[str, str], db: Session
) -> None:
    import calkit.google as gs
    from calkit.presentations import ProjectRef

    pid = "1AbCdEfGhIjKlMnOpQrStUv"
    info = {
        "id": pid,
        "title": "Poster",
        "kind": "presentation",
        "url": gs.get_file_url("presentation", pid),
        "modified_time": "2026-11-09T00:00:00.000Z",
    }
    calls = []

    class Client:
        def __init__(self, token):
            calls.append(("token", token))

        def create_presentation(self, title):
            calls.append(("create", title))
            return info

        def get_file_info(self, file_id):
            if file_id != pid:
                raise gs.GoogleError("Not found", 404)
            return info

        def put_figure(self, presentation_id, path, url, project=None):
            # Held in object storage only while Slides copies it
            fs = storage.get_object_fs()
            held = fs.find(figures_dir)
            calls.append(
                ("figure", path, [fs.cat(p) for p in held], url, project)
            )
            return {"replaced": 2, "added": False, "modified_time": "t2"}

        def get_slides(self, presentation_id):
            return {
                "page_size": [720.0, 405.0],
                "slides": [
                    {
                        "id": "p",
                        "notes": "",
                        "notes_id": "n1",
                        "is_skipped": False,
                        "bounds": [1.0, 2.0, 3.0, 4.0],
                    }
                ],
            }

        def tag_slides(self, presentation_id, tags):
            calls.append(("tags", tags))
            return len(tags)

        def get_components(self, presentation_id, kinds):
            calls.append(("find", tuple(kinds)))
            return [
                {
                    "kind": "value",
                    "path": "results/wake.json",
                    "key": "u",
                    "format": ".2f",
                    "slide_id": "s1",
                    "element_id": "box",
                    "tag": "calkit:results/wake.json?kind=value&key=u",
                    "text": "1.20",
                },
                {
                    "kind": "values",
                    "path": "",
                    "name": "wake",
                    "project": "calkit://calkit.io/alice/wake",
                    "slide_id": "s1",
                    "element_id": "table",
                    "tag": "calkit://calkit.io/alice/wake?kind=values&name=wake",
                    "rows": [["u", "1.20"]],
                },
            ]

        def put_components(self, presentation_id, values, tables):
            calls.append(("components", values, tables))
            return {
                "values": len(values),
                "tables": len(tables),
                "modified_time": "t3",
            }

        def get_comments(self, file_id):
            return [
                {
                    "id": "c",
                    "author": "Ian",
                    "created": "t0",
                    "text": "Why?",
                    "resolved": False,
                    "assignee": None,
                    "replies": [
                        {"author": "Pete", "created": "t1", "text": "OK"}
                    ],
                }
            ]

        def get_document(self, document_id):
            return {"revision_id": "r1", "n_tabs": 1, "body": {"content": []}}

        def edit_document(
            self, document_id, requests, revision_id, image_urls
        ):
            # They can be copied until this is done
            for url in image_urls.values():
                fpath = url.removeprefix("https://objects.test/").split("?")[0]
                calls.append(("image", memory_fs.cat_file(fpath)))
            if revision_id != "r1":
                raise gs.GoogleError("Edited meanwhile", 409)
            calls.append(("edits", requests))
            return info

        def export_file(self, file_id, mime_type):
            pptx = gs.FILE_KINDS["presentation"].export_mime_types[".pptx"]
            if mime_type == pptx:
                raise gs.GoogleError("Google is down", 503)
            return b"%PDF"

    figures_dir = (
        f"{storage.get_storage_root()}/{storage.GOOGLE_SLIDES_FIGURES_DIR}"
    )
    base = "/user/google/files"
    r = client.get("/user", headers=normal_user_token_headers)
    user = db.get(User, uuid.UUID(r.json()["id"]))
    assert user

    def save_google_token(scope):
        resp = {"access_token": "google-token", "expires_in": 3600}
        if scope is not None:
            resp["scope"] = scope
        users.save_google_token(session=db, user=user, google_resp=resp)

    def google_connected():
        r = client.get(
            "/user/connected-accounts", headers=normal_user_token_headers
        )
        return r.json()["google"]

    # Signing in with Google alone can't reach Drive, so the user is told
    # how to connect it
    save_google_token("openid email profile")
    assert not google_connected()
    r = client.get(f"{base}/{pid}", headers=normal_user_token_headers)
    assert r.status_code == 403
    assert "Connect Google Drive" in r.json()["detail"]
    # Connecting Drive gives a token with both, which a later save that
    # doesn't list its scopes, e.g., a refresh, keeps
    save_google_token(f"openid email {users.GOOGLE_DRIVE_SCOPE}")
    assert google_connected()
    save_google_token(None)
    assert google_connected()
    # One saved before scopes were recorded has them looked up in Google
    # once, which tells Drive from signing in alone
    credential = users.get_external_credential(
        session=db, user=user, provider="google", label="default"
    )
    assert credential
    for granted, connected in [
        ("openid email profile", False),
        (f"openid {users.GOOGLE_DRIVE_SCOPE}", True),
    ]:
        credential.scopes = None
        db.add(credential)
        db.commit()
        tokeninfo = SimpleNamespace(ok=True, json=lambda: {"scope": granted})
        with patch("app.users.requests.get", return_value=tokeninfo) as get:
            assert google_connected() == connected
            assert google_connected() == connected
        assert get.call_count == 1
        db.refresh(credential)
        assert credential.scopes == granted
    # Object storage is kept in memory, and its presigned URLs faked
    memory_fs = fsspec.filesystem("memory", skip_instance_cache=True)

    def get_object_url(fpath, expires=None, fs=None, **kwargs):
        return f"https://objects.test/{fpath}?Signature=x&Expires={expires}"

    with (
        patch("app.api.routes.users.calkit.google.Client", Client),
        patch("app.storage.get_object_fs", return_value=memory_fs),
        patch("app.storage.get_object_url", get_object_url),
    ):
        r = client.post(
            "/user/google/presentations",
            headers=normal_user_token_headers,
            json={"title": "Poster"},
        )
        assert r.status_code == 200
        assert r.json() == info
        assert ("token", "google-token") in calls
        assert ("create", "Poster") in calls
        r = client.get(f"{base}/{pid}", headers=normal_user_token_headers)
        assert r.json() == info
        r = client.get(f"{base}/missing", headers=normal_user_token_headers)
        assert r.status_code == 404
        r = client.post(
            f"{base}/{pid}/figures",
            headers=normal_user_token_headers,
            params={
                "path": "figures/rates.png",
                "project": "calkit://calkit.io/alice/wake",
            },
            files={"file": ("rates.png", b"png", "image/png")},
        )
        assert r.json() == {
            "replaced": 2,
            "added": False,
            "modified_time": "t2",
        }
        # A new image's link names the project the caller says it's from
        _, path, held, url, project = calls[-1]
        assert (path, held) == ("figures/rates.png", [b"png"])
        assert project == ProjectRef("calkit.io", "alice", "wake")
        assert "rates.png" in url and "Signature" in url
        assert not storage.get_object_fs().find(figures_dir)
        # A figure Slides can't show is refused before reaching Google
        r = client.post(
            f"{base}/{pid}/figures",
            headers=normal_user_token_headers,
            params={"path": "figures/rates.pdf"},
            files={"file": ("rates.pdf", b"pdf", "application/pdf")},
        )
        assert r.status_code == 422
        assert calls[-1][0] == "figure" and calls[-1][1].endswith(".png")
        r = client.get(
            f"{base}/{pid}/slides", headers=normal_user_token_headers
        )
        assert r.json()["slides"][0]["bounds"] == [1.0, 2.0, 3.0, 4.0]
        r = client.post(
            f"{base}/{pid}/slide-tags",
            headers=normal_user_token_headers,
            json={"tags": {"figures/setup.pdf": "p"}},
        )
        assert r.json() == {"tagged": 1}
        assert calls[-1] == ("tags", {"figures/setup.pdf": "p"})
        r = client.get(
            f"{base}/{pid}/export",
            headers=normal_user_token_headers,
            params={"format": "pdf"},
        )
        assert r.content == b"%PDF"
        assert r.headers["content-type"] == "application/pdf"
        # Google failing is the hub failing to reach it
        r = client.get(
            f"{base}/{pid}/export",
            headers=normal_user_token_headers,
            params={"format": "pptx"},
        )
        assert r.status_code == 502
        r = client.get(
            f"{base}/{pid}/export",
            headers=normal_user_token_headers,
            params={"format": "docx"},
        )
        assert r.status_code == 422
        # A document can be edited, unless someone else has meanwhile
        docs_base = "/user/google/docs"
        r = client.get(f"{docs_base}/{pid}", headers=normal_user_token_headers)
        assert r.status_code == 200, r.text
        assert r.json()["revision_id"] == "r1"
        r = client.get(
            f"{docs_base}/{pid}/comments", headers=normal_user_token_headers
        )
        assert r.status_code == 200, r.text
        assert r.json()[0]["text"] == "Why?"
        assert r.json()[0]["replies"][0]["author"] == "Pete"
        edits = [{"insertText": {"location": {"index": 1}, "text": "a"}}]
        for revision_id, status_code in [("r1", 200), ("r0", 409)]:
            r = client.post(
                f"{docs_base}/{pid}/edits",
                headers=normal_user_token_headers,
                json={"requests": edits, "revision_id": revision_id},
            )
            assert r.status_code == status_code, r.text
        assert calls.count(("edits", edits)) == 1
        # Images are only kept until Google has copied them, even if it
        # refuses the edits
        for revision_id, status_code in [("r1", 200), ("r0", 409)]:
            r = client.post(
                f"{docs_base}/{pid}/edits",
                headers=normal_user_token_headers,
                json={
                    "requests": edits,
                    "revision_id": revision_id,
                    "images": {
                        "../figures/a.png": base64.b64encode(b"A").decode(),
                        "b.jpg": base64.b64encode(b"B").decode(),
                    },
                },
            )
            assert r.status_code == status_code, r.text
            assert not memory_fs.find(figures_dir)
        assert calls.count(("image", b"A")) == 2
        assert calls.count(("image", b"B")) == 2
        for path, content in [("a.svg", "QQ=="), ("a.png", "not base64")]:
            r = client.post(
                f"{docs_base}/{pid}/edits",
                headers=normal_user_token_headers,
                json={
                    "requests": edits,
                    "revision_id": "r1",
                    "images": {path: content},
                },
            )
            assert r.status_code == 422, r.text
        # What it shows can be found, and values and tables put in, with
        # only the kinds released CLIs know unless more are asked for
        r = client.get(
            f"{base}/{pid}/components", headers=normal_user_token_headers
        )
        assert r.status_code == 200, r.text
        assert calls[-1] == ("find", ("figure", "value", "table"))
        tag = "calkit:results/wake.json?kind=value&key=u"
        assert r.json()[0]["tag"] == tag
        r = client.get(
            f"{base}/{pid}/components",
            headers=normal_user_token_headers,
            params={"kinds": ["value", "values"]},
        )
        assert calls[-1] == ("find", ("value", "values"))
        assert r.json()[1]["name"] == "wake"
        assert r.json()[1]["project"] == "calkit://calkit.io/alice/wake"
        r = client.get(
            f"{base}/{pid}/components",
            headers=normal_user_token_headers,
            params={"kinds": ["plot"]},
        )
        assert r.status_code == 422
        r = client.put(
            f"{base}/{pid}/components",
            headers=normal_user_token_headers,
            json={"values": {tag: "1.50"}},
        )
        assert r.json() == {"values": 1, "tables": 0, "modified_time": "t3"}
        assert calls[-1] == ("components", {tag: "1.50"}, {})
    # Google's file picker gets the user's token, the picker's key, and the
    # Cloud project's number, once the hub has a key for it
    with patch("app.api.routes.users.settings.GOOGLE_PICKER_API_KEY", None):
        r = client.get(
            "/user/google/picker", headers=normal_user_token_headers
        )
    assert r.status_code == 503
    with (
        patch(
            "app.api.routes.users.settings.GOOGLE_PICKER_API_KEY", "picker-key"
        ),
        patch(
            "app.api.routes.users.settings.GOOGLE_CLIENT_ID",
            "123456-abc.apps.googleusercontent.com",
        ),
    ):
        r = client.get(
            "/user/google/picker", headers=normal_user_token_headers
        )
    assert r.json() == {
        "access_token": "google-token",
        "api_key": "picker-key",
        "app_id": "123456",
    }
    # Disconnecting takes back what Calkit shared of the files it linked,
    # while it still can, then revokes Calkit's access at Google too
    with (
        patch("app.projects.unlink_google_files") as unlink,
        patch("app.users.requests.post") as revoke,
    ):
        r = client.delete(
            "/user/external-credentials/google",
            headers=normal_user_token_headers,
        )
    assert r.status_code == 200
    assert all(
        link.user_id == user.id for link in unlink.call_args.kwargs["links"]
    )
    assert revoke.call_args.kwargs["data"] == {"token": "google-token"}
    assert not google_connected()


def test_huggingface_login_keeps_storage_account(
    client: TestClient, db: Session
) -> None:
    import json
    from datetime import timedelta

    from app.core import utcnow
    from app.models import StorageResource

    email = random_email()
    headers = authentication_token_from_email(
        client=client, email=email, db=db
    )
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None
    users.save_external_credential(
        session=db,
        user=user,
        provider="huggingface",
        secret_payload=json.dumps({"access_token": "hf_old"}),
        provider_account_id="first",
        expires=utcnow() + timedelta(hours=1),
    )
    resource = StorageResource(
        owner_account_id=user.account.id,
        kind="hf-bucket",
        bucket="first/project",
        credential_user_id=user.id,
    )
    db.add(resource)
    db.commit()

    def login(userinfo: SimpleNamespace) -> int:
        token = SimpleNamespace(
            status_code=200, json=lambda: {"access_token": "hf_new"}
        )
        with (
            patch("app.api.routes.users.settings.HF_CLIENT_ID", "id"),
            patch("app.api.routes.users.settings.HF_CLIENT_SECRET", "secret"),
            patch("requests.post", return_value=token),
            patch("requests.get", return_value=userinfo),
        ):
            response = client.post(
                "/user/huggingface-auth",
                headers=headers,
                json={"code": "code", "redirect_uri": "https://x/cb"},
            )
        db.expire_all()
        return response.status_code

    def get_account() -> tuple[str | None, str]:
        credential = users.get_external_credential(
            session=db, user=user, provider="huggingface"
        )
        assert credential is not None
        secret = json.loads(users.decrypt_secret(credential.secret_payload))
        return credential.provider_account_id, secret["access_token"]

    def info(username: str) -> SimpleNamespace:
        return SimpleNamespace(
            ok=True, json=lambda: {"preferred_username": username, "orgs": []}
        )

    # A different HF user can't take over storage, nor one that can't be
    # identified
    assert login(info("second")) == 409
    assert login(SimpleNamespace(ok=False)) == 502
    assert get_account() == ("first", "hf_old")
    # The same one can log in again
    assert login(info("First")) == 200
    assert get_account()[1] == "hf_new"
    # And with no storage, so can anyone
    db.delete(db.get(StorageResource, resource.id))
    db.commit()
    # But not one connected to another Calkit account
    from app.tests import create_random_user

    users.save_external_credential(
        session=db,
        user=create_random_user(db),
        provider="huggingface",
        secret_payload=json.dumps({"access_token": "hf_other"}),
        provider_account_id="Taken",
    )
    assert login(info("taken")) == 409
    assert login(info("second")) == 200
    assert get_account()[0] == "second"


def test_disconnect_huggingface_with_storage(
    client: TestClient, db: Session
) -> None:
    import json
    from datetime import timedelta

    from app.core import utcnow
    from app.models import Project, ProjectStorageHistory, StorageResource

    email = random_email()
    headers = authentication_token_from_email(
        client=client, email=email, db=db
    )
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None
    url = "/user/external-credentials/huggingface"

    def connect() -> None:
        users.save_external_credential(
            session=db,
            user=user,
            provider="huggingface",
            secret_payload=json.dumps({"access_token": "hf"}),
            expires=utcnow() + timedelta(hours=1),
        )

    def is_connected() -> bool:
        db.expire_all()
        return (
            users.get_external_credential(
                session=db, user=user, provider="huggingface"
            )
            is not None
        )

    def add_bucket() -> tuple[uuid.UUID, uuid.UUID]:
        project = Project(
            name=f"hf-{uuid.uuid4().hex[:8]}",
            title="HF project",
            git_repo_url=f"https://github.com/someone/hf-{uuid.uuid4().hex[:8]}",
            owner_account_id=user.account.id,
            owner_account=user.account,
        )
        db.add(project)
        db.commit()
        resource = StorageResource(
            owner_account_id=user.account.id,
            project_id=project.id,
            kind="hf-bucket",
            bucket=f"someone/{project.name}",
            credential_user_id=user.id,
        )
        db.add(resource)
        db.commit()
        db.add(
            ProjectStorageHistory(
                project_id=project.id, storage_resource_id=resource.id
            )
        )
        project.dvc_storage_id = resource.id
        db.add(project)
        db.commit()
        return project.id, resource.id

    # Without storage, it's a plain disconnect
    connect()
    response = client.delete(url, headers=headers)
    assert response.status_code == 200
    assert not is_connected()
    # With storage, it has to be told what to do with it
    connect()
    project_id, resource_id = add_bucket()
    response = client.delete(url, headers=headers)
    assert response.status_code == 409
    assert is_connected()
    # Connected storage can't be deleted through the hub
    response = client.delete(
        url, headers=headers, params={"storage_action": "delete"}
    )
    assert response.status_code == 422
    assert is_connected()
    # Orphaned storage is forgotten, and its project goes back to the hub's
    with patch("app.api.routes.users.mixpanel") as mp:
        response = client.delete(
            url, headers=headers, params={"storage_action": "orphan"}
        )
    assert response.status_code == 200
    assert mp.user_disconnected_with_storage.call_args.args[2] == "orphan"
    assert mp.user_disconnected_with_storage.call_args.kwargs == {
        "n_storage": 1,
        "n_projects": 1,
    }
    assert not is_connected()
    assert db.get(StorageResource, resource_id) is None
    project = db.get(Project, project_id)
    assert project is not None and project.dvc_storage_id is None
    # Transferred storage has to fit in the plan, and HF stays connected
    # until the copy is done on the worker
    connect()
    project_id, resource_id = add_bucket()
    with (
        patch(
            "app.storage.get_resource_gb_to_copy",
            return_value={user.account.name: 9.0},
        ),
        patch("app.api.routes.users.get_storage_usage", return_value=2.0),
        patch("app.tasks.enqueue_storage_transfer", return_value=True) as q,
    ):
        response = client.delete(
            url, headers=headers, params={"storage_action": "transfer"}
        )
        assert response.status_code == 413
        q.assert_not_called()
        db.expire_all()
        project = db.get(Project, project_id)
        assert project is not None and project.dvc_storage_id == resource_id
        with patch(
            "app.storage.get_resource_gb_to_copy",
            return_value={user.account.name: 1.0},
        ):
            response = client.delete(
                url, headers=headers, params={"storage_action": "transfer"}
            )
        assert response.status_code == 200
        q.assert_called_once_with(str(user.id), "huggingface", label="default")
    assert is_connected()
    assert db.get(StorageResource, resource_id) is not None
    # One at a time
    with patch(
        "app.tasks.get_storage_transfer_status",
        return_value=("running", None, "huggingface", "default"),
    ):
        response = client.delete(
            url, headers=headers, params={"storage_action": "transfer"}
        )
    assert response.status_code == 409
    # Without a worker, nothing changes hands
    with (
        patch("app.storage.get_resource_gb_to_copy", return_value={}),
        patch("app.tasks.enqueue_storage_transfer", return_value=False),
    ):
        response = client.delete(
            url, headers=headers, params={"storage_action": "transfer"}
        )
    assert response.status_code == 503
    assert is_connected()
    # An HF outage doesn't show the account as disconnected
    with patch(
        "app.users.get_huggingface_token",
        side_effect=HTTPException(503, "Hugging Face unavailable"),
    ):
        response = client.get("/user/connected-accounts", headers=headers)
    assert response.json()["huggingface"]


def test_connect_box(client: TestClient, db: Session) -> None:
    import json
    import urllib.parse
    from datetime import timedelta

    from app.core import utcnow
    from app.models import StorageResource

    email = random_email()
    headers = authentication_token_from_email(
        client=client, email=email, db=db
    )
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None
    # Unavailable until the hub has a Box app
    with patch("app.api.routes.users.settings.BOX_CLIENT_ID", None):
        response = client.post(
            "/user/box-auth/start", headers=headers, json={"state": "s"}
        )
    assert response.status_code == 501
    with (
        patch("app.api.routes.users.settings.BOX_CLIENT_ID", "id"),
        patch("app.api.routes.users.settings.BOX_CLIENT_SECRET", "secret"),
    ):
        response = client.post(
            "/user/box-auth/start", headers=headers, json={"state": "s"}
        )
    assert response.status_code == 200
    started = response.json()
    assert started["redirect_uri"].endswith("/auth/box")
    params = urllib.parse.parse_qs(
        urllib.parse.urlparse(started["authorize_url"]).query
    )
    assert params["client_id"] == ["id"]
    assert params["state"] == ["s"]
    assert params["scope"] == ["root_readwrite"]
    assert params["redirect_uri"] == [started["redirect_uri"]]

    def login(account_id: str, me_ok: bool = True) -> int:
        token = SimpleNamespace(
            status_code=200,
            json=lambda: {
                "access_token": f"access_{account_id}",
                "refresh_token": f"refresh_{account_id}",
                "expires_in": 3600,
            },
        )
        me = SimpleNamespace(
            ok=me_ok,
            json=lambda: {
                "id": account_id,
                "login": f"{account_id}@example.edu",
                "name": account_id,
                "enterprise": {"name": "Some University"},
            },
        )
        with (
            patch("app.api.routes.users.settings.BOX_CLIENT_ID", "id"),
            patch("app.api.routes.users.settings.BOX_CLIENT_SECRET", "secret"),
            patch("requests.post", return_value=token) as post,
            patch("requests.get", return_value=me),
        ):
            response = client.post(
                "/user/box-auth",
                headers=headers,
                json={"code": "code", "redirect_uri": started["redirect_uri"]},
            )
        assert post.call_args.kwargs["data"]["client_secret"] == "secret"
        db.expire_all()
        return response.status_code

    assert login("1") == 200
    response = client.get("/user/connected-accounts", headers=headers)
    assert response.json()["box"] is True
    assert response.json()["account_names"]["box"] == (
        "1@example.edu (Some University)"
    )
    # HF storage doesn't stop switching Box accounts, but Box storage does
    resource = StorageResource(
        owner_account_id=user.account.id,
        project_id=None,
        name="hf",
        kind="hf-bucket",
        bucket="someone/bucket",
        credential_user_id=user.id,
    )
    db.add(resource)
    db.commit()
    assert login("2") == 200
    resource.kind = "box-folder"
    db.add(resource)
    db.commit()
    resource_id = resource.id
    assert login("3") == 409
    assert login("2", me_ok=False) == 502
    credential = users.get_external_credential(
        session=db, user=user, provider="box"
    )
    assert credential is not None
    assert credential.provider_account_id == "2"
    secret = json.loads(users.decrypt_secret(credential.secret_payload))
    assert secret == {"access_token": "access_2", "refresh_token": "refresh_2"}
    assert credential.expires is not None
    assert credential.expires > utcnow() + timedelta(minutes=55)
    # Disconnecting with Box storage needs a choice about it
    response = client.delete("/user/external-credentials/box", headers=headers)
    assert response.status_code == 409
    # And the tokens are revoked at Box too
    with patch("requests.post") as revoke:
        response = client.delete(
            "/user/external-credentials/box",
            headers=headers,
            params={"storage_action": "orphan"},
        )
    assert response.status_code == 200
    assert {c.kwargs["data"]["token"] for c in revoke.call_args_list} == {
        "access_2",
        "refresh_2",
    }
    db.expire_all()
    assert db.get(StorageResource, resource_id) is None
    assert (
        users.get_external_credential(session=db, user=user, provider="box")
        is None
    )
    # A Box account can only belong to one Calkit account
    from app.tests import create_random_user

    users.save_external_credential(
        session=db,
        user=create_random_user(db),
        provider="box",
        secret_payload=json.dumps({"access_token": "a", "refresh_token": "r"}),
        provider_account_id="7",
    )
    assert login("7") == 409
    assert login("8") == 200


def test_connect_invenio_services(client: TestClient, db: Session) -> None:
    import json
    import urllib.parse
    from collections.abc import Iterator
    from contextlib import contextmanager
    from datetime import timedelta
    from typing import Any

    import requests

    from app.core import utcnow
    from app.models import UserExternalCredential, UserZenodoToken
    from app.security import decrypt_secret, encrypt_secret

    email = random_email()
    headers = authentication_token_from_email(
        client=client, email=email, db=db
    )
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None

    @contextmanager
    def use_caltechdata_client() -> Iterator[None]:
        with (
            patch("app.config.settings.CALTECHDATA_CLIENT_ID", "id"),
            patch("app.config.settings.CALTECHDATA_CLIENT_SECRET", "secret"),
            patch("app.config.settings.CALTECHDATA_URL", None),
        ):
            yield

    # CaltechDATA is unavailable until the hub has an OAuth client there
    with (
        patch("app.config.settings.CALTECHDATA_CLIENT_ID", None),
        patch("app.config.settings.CALTECHDATA_CLIENT_SECRET", None),
    ):
        response = client.post(
            "/user/caltechdata-auth/start",
            headers=headers,
            json={"state": "s"},
        )
        assert response.status_code == 501
        response = client.post(
            "/user/caltechdata-auth",
            headers=headers,
            json={"code": "code", "redirect_uri": "http://x/auth/caltechdata"},
        )
        assert response.status_code == 501
        response = client.get("/user/caltechdata-token", headers=headers)
        assert response.status_code == 501
        response = client.get("/user/connected-accounts", headers=headers)
        assert response.status_code == 200
        assert response.json()["caltechdata"] is False
    # It's CaltechDATA itself in every environment, since its instance for
    # testing has no way to register an OAuth client, unless the hub says
    with use_caltechdata_client():
        response = client.post(
            "/user/caltechdata-auth/start",
            headers=headers,
            json={"state": "s"},
        )
        assert response.status_code == 200
        started = response.json()
        with patch(
            "app.config.settings.CALTECHDATA_URL",
            "https://data.caltechlibrary.dev/",
        ):
            response = client.post(
                "/user/caltechdata-auth/start",
                headers=headers,
                json={"state": "s"},
            )
        assert response.json()["authorize_url"].startswith(
            "https://data.caltechlibrary.dev/oauth/authorize?"
        )
        # Not connected is a 409, since the CLI takes a 401 as its own login
        # to the hub having failed
        response = client.get("/user/caltechdata-token", headers=headers)
        assert response.status_code == 409
        response = client.get("/user/connected-accounts", headers=headers)
        assert response.json()["caltechdata"] is False
    assert started["redirect_uri"].endswith("/auth/caltechdata")
    assert started["authorize_url"].startswith(
        "https://data.caltech.edu/oauth/authorize?"
    )
    params = urllib.parse.parse_qs(
        urllib.parse.urlparse(started["authorize_url"]).query
    )
    assert params["client_id"] == ["id"]
    assert params["state"] == ["s"]
    assert params["scope"] == ["user:email"]
    assert params["response_type"] == ["code"]
    assert params["redirect_uri"] == [started["redirect_uri"]]

    def get_token_resp(
        status_code: int, body: dict[str, Any]
    ) -> SimpleNamespace:
        return SimpleNamespace(
            status_code=status_code, json=lambda: body, text=json.dumps(body)
        )

    def raise_not_json() -> None:
        raise ValueError("Not JSON")

    def get_credential(service: str) -> UserExternalCredential | None:
        db.expire_all()
        return users.get_external_credential(
            session=db, user=user, provider=service
        )

    def expire_credential(service: str) -> None:
        credential = get_credential(service)
        assert credential is not None
        credential.expires = utcnow() - timedelta(minutes=1)
        db.add(credential)
        db.commit()

    # A refused code says why, and anything else the service answers with,
    # e.g., a page from in front of it, or nothing at all, is an outage
    refused = {"error": "invalid_grant", "error_description": "Bad code"}
    for answer, status_code, detail in [
        (get_token_resp(400, refused), 400, "Bad code"),
        (get_token_resp(400, {}), 400, "CaltechDATA refused the connection"),
        (get_token_resp(502, refused), 503, "CaltechDATA unavailable"),
        (
            SimpleNamespace(status_code=403, json=raise_not_json, text="<p>"),
            503,
            "CaltechDATA unavailable",
        ),
        (requests.ConnectionError("down"), 503, "CaltechDATA unavailable"),
    ]:
        with (
            use_caltechdata_client(),
            patch("requests.post", side_effect=[answer]),
        ):
            response = client.post(
                "/user/caltechdata-auth",
                headers=headers,
                json={"code": "code", "redirect_uri": started["redirect_uri"]},
            )
        assert response.status_code == status_code
        assert response.json()["detail"] == detail
    assert get_credential("caltechdata") is None
    # Connecting exchanges the code for tokens, saved with whose they are
    token_resp = get_token_resp(
        200,
        {
            "access_token": "access_1",
            "refresh_token": "refresh_1",
            "expires_in": 3600,
            "token_type": "Bearer",
            "scope": "user:email",
            "user": {"id": "12", "email": "someone@example.edu"},
        },
    )
    with (
        use_caltechdata_client(),
        patch("requests.post", return_value=token_resp) as post,
    ):
        response = client.post(
            "/user/caltechdata-auth",
            headers=headers,
            json={"code": "code", "redirect_uri": started["redirect_uri"]},
        )
        assert response.status_code == 200, response.text
        assert post.call_args.args == ("https://data.caltech.edu/oauth/token",)
        assert post.call_args.kwargs["data"] == dict(
            client_id="id",
            client_secret="secret",
            grant_type="authorization_code",
            code="code",
            redirect_uri=started["redirect_uri"],
        )
        credential = get_credential("caltechdata")
        assert credential is not None
        assert credential.provider_account_id == "12"
        assert credential.scopes == "user:email"
        assert credential.expires is not None
        assert credential.expires > utcnow() + timedelta(minutes=55)
        assert json.loads(decrypt_secret(credential.secret_payload)) == {
            "access_token": "access_1",
            "refresh_token": "refresh_1",
        }
        # A token that isn't about to expire is handed out as it is, with
        # the API of the instance it's for
        response = client.get("/user/caltechdata-token", headers=headers)
        assert response.status_code == 200
        assert response.json() == {
            "access_token": "access_1",
            "base_url": "https://data.caltech.edu/api",
        }
        with patch(
            "app.config.settings.CALTECHDATA_URL",
            "https://data.caltechlibrary.dev",
        ):
            response = client.get("/user/caltechdata-token", headers=headers)
        assert response.json()["base_url"] == (
            "https://data.caltechlibrary.dev/api"
        )
        response = client.get("/user/connected-accounts", headers=headers)
        assert response.json()["caltechdata"] is True
        assert response.json()["account_names"]["caltechdata"] == (
            "someone@example.edu"
        )
        assert post.call_count == 1
    # One about to expire is refreshed first, keeping what the response
    # leaves out
    expire_credential("caltechdata")
    refreshed = get_token_resp(
        200, {"access_token": "access_2", "expires_in": 3600}
    )
    with (
        use_caltechdata_client(),
        patch("requests.post", return_value=refreshed) as post,
    ):
        response = client.get("/user/caltechdata-token", headers=headers)
        assert response.status_code == 200
        assert response.json()["access_token"] == "access_2"
        assert post.call_args.args == ("https://data.caltech.edu/oauth/token",)
        assert post.call_args.kwargs["data"] == dict(
            client_id="id",
            client_secret="secret",
            grant_type="refresh_token",
            refresh_token="refresh_1",
        )
    credential = get_credential("caltechdata")
    assert credential is not None
    assert credential.provider_account_id == "12"
    assert credential.scopes == "user:email"
    assert credential.metadata_json == {"login": "someone@example.edu"}
    assert json.loads(decrypt_secret(credential.secret_payload)) == {
        "access_token": "access_2",
        "refresh_token": "refresh_1",
    }
    assert credential.expires is not None and credential.expires > utcnow()
    # An outage leaves the account connected
    expire_credential("caltechdata")
    with (
        use_caltechdata_client(),
        patch("requests.post", return_value=get_token_resp(502, {})),
    ):
        response = client.get("/user/caltechdata-token", headers=headers)
        assert response.status_code == 503
        response = client.get("/user/connected-accounts", headers=headers)
        assert response.json()["caltechdata"] is True
    assert get_credential("caltechdata") is not None
    # A refused refresh token disconnects it
    with (
        use_caltechdata_client(),
        patch(
            "requests.post",
            return_value=get_token_resp(400, {"error": "invalid_grant"}),
        ),
    ):
        response = client.get("/user/caltechdata-token", headers=headers)
        assert response.status_code == 409
        assert "reconnect" in response.json()["detail"]
    assert get_credential("caltechdata") is None
    # Disconnecting deletes the tokens
    with (
        use_caltechdata_client(),
        patch("requests.post", return_value=token_resp),
    ):
        response = client.post(
            "/user/caltechdata-auth",
            headers=headers,
            json={"code": "code", "redirect_uri": started["redirect_uri"]},
        )
        assert response.status_code == 200
        response = client.delete(
            "/user/external-credentials/caltechdata", headers=headers
        )
        assert response.status_code == 200
        assert response.json()["message"] == "CaltechDATA account disconnected"
    assert get_credential("caltechdata") is None
    # Zenodo connects the same way, with the routes released CLIs use, on
    # its instance for testing outside production
    response = client.get("/user/zenodo-token", headers=headers)
    assert response.status_code == 401
    assert response.json()["detail"] == (
        "User needs to authenticate with Zenodo"
    )
    zenodo_resp = get_token_resp(
        200,
        {
            "access_token": "zenodo_access_1",
            "refresh_token": "zenodo_refresh_1",
            "expires_in": 3600,
            "token_type": "Bearer",
            "scope": "deposit:write deposit:actions",
            "user": {"id": "34"},
        },
    )
    with (
        patch("app.config.settings.ZENODO_CLIENT_ID", "zenodo-id"),
        patch("app.config.settings.ZENODO_CLIENT_SECRET", "zenodo-secret"),
        patch("requests.post", return_value=zenodo_resp) as post,
    ):
        response = client.post(
            "/user/zenodo-auth",
            headers=headers,
            json={"code": "code", "redirect_uri": "http://x/auth/zenodo"},
        )
        assert response.status_code == 200, response.text
        assert post.call_args.args == (
            "https://sandbox.zenodo.org/oauth/token",
        )
        assert post.call_args.kwargs["data"]["client_id"] == "zenodo-id"
        response = client.get("/user/zenodo-token", headers=headers)
        assert response.json() == {
            "access_token": "zenodo_access_1",
            "base_url": "https://sandbox.zenodo.org/api",
        }
        response = client.get("/user/connected-accounts", headers=headers)
        assert response.json()["zenodo"] is True
        # Named by its ID, since Zenodo isn't asked for an email
        assert response.json()["account_names"]["zenodo"] == "34"
        assert post.call_count == 1
    db.expire_all()
    db.refresh(user)
    assert user.zenodo_user_id == "34"
    response = client.delete(
        "/user/external-credentials/zenodo", headers=headers
    )
    assert response.json()["message"] == "Zenodo account disconnected"
    assert get_credential("zenodo") is None
    # A Zenodo token from before credentials shared a table still works
    db.add(
        UserZenodoToken(
            user_id=user.id,
            access_token=encrypt_secret("legacy_access"),
            refresh_token=encrypt_secret("legacy_refresh"),
            expires=utcnow() + timedelta(hours=1),
            refresh_token_expires=None,
        )
    )
    db.commit()
    response = client.get("/user/zenodo-token", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["access_token"] == "legacy_access"
    credential = get_credential("zenodo")
    assert credential is not None
    assert json.loads(decrypt_secret(credential.secret_payload)) == {
        "access_token": "legacy_access",
        "refresh_token": "legacy_refresh",
    }


def test_s3_connections(client: TestClient, db: Session) -> None:
    from app.models import StorageResource

    email = random_email()
    headers = authentication_token_from_email(
        client=client, email=email, db=db
    )
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None
    keys = {
        "endpoint_url": "http://minio:9000/",
        "access_key_id": "key-id",
        "secret_access_key": "secret",
    }
    url = "/user/s3-connections"
    assert client.get(url, headers=headers).json() == []
    for body in (
        keys | {"name": "Bad_Name"},
        keys | {"name": "x"},
        keys | {"name": "osn", "endpoint_url": "https://host:abc"},
    ):
        response = client.post(url, headers=headers, json=body)
        assert response.status_code == 422, body
    # Only saved connections can have their keys replaced
    response = client.put(f"{url}/osn", headers=headers, json=keys)
    assert response.status_code == 404
    response = client.post(url, headers=headers, json=keys | {"name": "osn"})
    assert response.status_code == 200
    response = client.post(url, headers=headers, json=keys | {"name": "osn"})
    assert response.status_code == 409
    listed = client.get(url, headers=headers).json()
    assert [
        (c["name"], c["endpoint_url"], c["access_key_id"]) for c in listed
    ] == [("osn", "http://minio:9000", "key-id")]
    # Secrets never go back out
    assert "secret" not in str(listed)
    # Storage is found at its connection's endpoint, so that can't change
    # under it, but the keys can
    credential = users.get_external_credential(
        session=db, user=user, provider="s3", label="osn"
    )
    assert credential is not None
    resource = StorageResource(
        owner_account_id=user.account.id,
        name="osn",
        kind="s3-bucket",
        bucket="bucket",
        credential_user_id=user.id,
        credential_id=credential.id,
    )
    db.add(resource)
    db.commit()
    resource_id = resource.id
    response = client.put(
        f"{url}/osn",
        headers=headers,
        json=keys | {"endpoint_url": "http://elsewhere:9000"},
    )
    assert response.status_code == 409
    response = client.put(
        f"{url}/osn", headers=headers, json=keys | {"access_key_id": "new-id"}
    )
    assert response.status_code == 200
    assert response.json()["access_key_id"] == "new-id"
    db.expire_all()
    assert db.get(StorageResource, resource_id) is not None
    # Removing it needs a choice for its storage, which is only its own
    response = client.get(
        "/user/storage/s3", headers=headers, params={"connection": "other"}
    )
    assert response.json() == []
    response = client.get(
        "/user/storage/s3", headers=headers, params={"connection": "osn"}
    )
    assert [r["id"] for r in response.json()] == [str(resource_id)]
    # It's removed by name, not as the account's only S3 credential
    response = client.delete("/user/external-credentials/s3", headers=headers)
    assert response.status_code == 404
    assert client.delete(f"{url}/nope", headers=headers).status_code == 404
    response = client.delete(f"{url}/osn", headers=headers)
    assert response.status_code == 409
    response = client.delete(
        f"{url}/osn", headers=headers, params={"storage_action": "orphan"}
    )
    assert response.status_code == 200
    assert client.get(url, headers=headers).json() == []
    db.expire_all()
    assert db.get(StorageResource, resource_id) is None

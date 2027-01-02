import uuid
import zlib
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import jwt
import pytest
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from httpx import Response
from jwt.algorithms import RSAAlgorithm
from sqlmodel import Session, select

from app import mixpanel, users
from app.api.routes import login
from app.config import settings
from app.core import utcnow
from app.models import DeviceAuth, RefreshToken, User, UserCreate, UserToken
from app.models.core import (
    ROLE_IDS,
    Account,
    Org,
    Project,
    UserOrgMembership,
    UserProjectAccess,
)
from app.security import (
    generate_email_verification_token,
    generate_password_reset_token,
    hash_refresh_token,
    verify_password,
)


def test_get_access_token(client: TestClient) -> None:
    login_data = {
        "username": settings.FIRST_SUPERUSER,
        "password": settings.FIRST_SUPERUSER_PASSWORD,
    }
    r = client.post("/login/access-token", data=login_data)
    tokens = r.json()
    assert r.status_code == 200
    assert "access_token" in tokens
    assert tokens["access_token"]
    assert "refresh_token" in tokens
    assert tokens["refresh_token"]
    assert "expires_in" in tokens
    assert tokens["expires_in"] > 0


def test_password_login_saves_consent_and_reports_first_login(
    client: TestClient, db: Session
) -> None:
    email = f"pw-{uuid.uuid4().hex[:8]}@example.com"
    user = users.create_user(
        session=db,
        user_create=UserCreate(email=email, password="testpassword123"),
    )
    assert user.analytics_consent is None
    login_data = {
        "username": email,
        "password": "testpassword123",
        "analytics_consent": "true",
    }
    with patch.object(mixpanel.mp, "track") as mp_track:
        r = client.post("/login/access-token", data=login_data)
        assert r.status_code == 200, r.text
        # A second login with the opposite answer neither changes the
        # account's answer nor counts as first
        login_data["analytics_consent"] = "false"
        r = client.post("/login/access-token", data=login_data)
        assert r.status_code == 200, r.text
    db.refresh(user)
    assert user.analytics_consent is True
    assert [c.kwargs["properties"] for c in mp_track.call_args_list] == [
        {"provider": "email", "first": True},
        {"provider": "email", "first": False},
    ]
    assert all(
        c.kwargs["event_name"] == "Logged in" for c in mp_track.call_args_list
    )


def test_refresh_access_token_rotates(
    client: TestClient,
    db: Session,
) -> None:
    login_data = {
        "username": settings.FIRST_SUPERUSER,
        "password": settings.FIRST_SUPERUSER_PASSWORD,
    }
    r = client.post("/login/access-token", data=login_data)
    assert r.status_code == 200
    initial = r.json()
    initial_refresh = initial["refresh_token"]
    r = client.post(
        "/login/refresh",
        json={"refresh_token": initial_refresh},
    )
    assert r.status_code == 200
    rotated = r.json()
    assert rotated["access_token"]
    assert rotated["refresh_token"]
    assert rotated["refresh_token"] != initial_refresh
    assert rotated["expires_in"] > 0
    # Rotated token should work for authenticated endpoint.
    headers = {"Authorization": f"Bearer {rotated['access_token']}"}
    r = client.post(
        "/login/test-token",
        headers=headers,
    )
    assert r.status_code == 200
    # Within the rotation grace window the old token still works, so an
    # interrupted rotation (the client reloaded before storing the new token)
    # can retry with it and get a fresh pair instead of being stranded.
    r = client.post(
        "/login/refresh",
        json={"refresh_token": initial_refresh},
    )
    assert r.status_code == 200
    assert r.json()["refresh_token"] != initial_refresh
    retried = r.json()
    old_hash = hash_refresh_token(initial_refresh)
    old_token = db.exec(
        select(RefreshToken).where(RefreshToken.token_hash == old_hash)
    ).first()
    assert old_token is not None
    # It isn't hard-deactivated; its expiry is shortened to the brief grace
    # window (far below the 90-day default), so it lapses shortly after.
    assert old_token.is_active is True
    assert old_token.expires < utcnow() + timedelta(minutes=5)
    # Once that window passes, the old token is rejected.
    old_token.expires = utcnow() - timedelta(seconds=1)
    db.add(old_token)
    db.commit()
    r = client.post(
        "/login/refresh",
        json={"refresh_token": initial_refresh},
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "Refresh token has expired"
    # Using it after the grace window, which a copy someone else holds would
    # be, ends the whole sign-in, including the tokens it was rotated into
    assert old_token.rotated_at is not None
    old_token.rotated_at = utcnow() - timedelta(
        seconds=login.REFRESH_ROTATION_GRACE_SECONDS + 1
    )
    db.add(old_token)
    db.commit()
    r = client.post("/login/refresh", json={"refresh_token": initial_refresh})
    assert r.status_code == 401
    for tokens in [rotated, retried]:
        r = client.post(
            "/login/refresh", json={"refresh_token": tokens["refresh_token"]}
        )
        assert r.status_code == 401
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}
        assert client.get("/user/totp", headers=headers).status_code == 403


def test_sign_out(client: TestClient, db: Session) -> None:
    password = "sign-out-password"
    user = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"out-{uuid.uuid4().hex[:8]}@example.com", password=password
        ),
    )

    def sign_in() -> tuple[dict[str, str], str]:
        r = client.post(
            "/login/access-token",
            data={"username": user.email, "password": password},
        )
        assert r.status_code == 200, r.text
        tokens = r.json()
        return (
            {"Authorization": f"Bearer {tokens['access_token']}"},
            tokens["refresh_token"],
        )

    def is_live(headers: dict[str, str], refresh: str | None = None) -> bool:
        live = client.get("/user/totp", headers=headers).status_code == 200
        if refresh is not None:
            r = client.post("/login/refresh", json={"refresh_token": refresh})
            assert (r.status_code == 200) == live
        return live

    # Signing out ends only that sign-in, and clears its second factor, and
    # a CLI login it authorized that no CLI has picked up yet
    first, first_refresh = sign_in()
    second, second_refresh = sign_in()
    r = client.post("/login/device")
    device_code = r.json()["device_code"]
    r = client.post(
        "/login/device/authorize",
        headers=first,
        json={"device_code": device_code},
    )
    assert r.status_code == 200, r.text
    r = client.post("/logout", headers=first)
    assert r.status_code == 200, r.text
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"{users.SECOND_FACTOR_COOKIE}=")
    assert "Max-Age=0" in cookie and "Path=/" in cookie
    assert not is_live(first, first_refresh)
    assert is_live(second)
    r = client.post("/login/device/token", json={"device_code": device_code})
    assert r.status_code == 404
    # So does signing out with just the refresh token, e.g., once the access
    # token has expired
    r = client.post("/logout", json={"refresh_token": second_refresh})
    assert r.status_code == 200, r.text
    assert not is_live(second)
    # Signing out with anything else, or nothing, does nothing but clear the
    # cookie
    third, third_refresh = sign_in()
    for headers in [{}, {"Authorization": "Bearer nonsense"}]:
        r = client.post("/logout", headers=headers)
        assert r.status_code == 200, r.text
    assert is_live(third, third_refresh)


def test_refresh_access_token_invalid(client: TestClient) -> None:
    r = client.post(
        "/login/refresh",
        json={"refresh_token": "not-a-real-refresh-token"},
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid refresh token"


def test_refresh_access_token_expired(client: TestClient, db: Session) -> None:
    user = db.exec(
        select(User).where(User.email == settings.FIRST_SUPERUSER)
    ).first()
    assert user is not None

    refresh_raw = "expired-refresh-token"
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hash_refresh_token(refresh_raw),
            expires=utcnow() - timedelta(minutes=1),
            description="expired test token",
        )
    )
    db.commit()

    r = client.post(
        "/login/refresh",
        json={"refresh_token": refresh_raw},
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "Refresh token has expired"


def test_refresh_access_token_inactive_user(
    client: TestClient, db: Session
) -> None:
    user = users.create_user(
        session=db,
        user_create=UserCreate(
            email="inactive-refresh-user@example.com",
            password="test-password-123",
        ),
    )
    user.is_active = False
    db.add(user)
    db.commit()
    refresh_raw = "inactive-user-refresh-token"
    token_hash = hash_refresh_token(refresh_raw)
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash=token_hash,
            expires=utcnow() + timedelta(minutes=5),
            description="inactive user token",
        )
    )
    db.commit()
    r = client.post(
        "/login/refresh",
        json={"refresh_token": refresh_raw},
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "User is not active"
    stored = db.exec(
        select(RefreshToken).where(RefreshToken.token_hash == token_hash)
    ).first()
    assert stored is not None
    assert stored.is_active is False


def test_get_access_token_incorrect_password(client: TestClient) -> None:
    login_data = {
        "username": settings.FIRST_SUPERUSER,
        "password": "incorrect",
    }
    r = client.post("/login/access-token", data=login_data)
    assert r.status_code == 400


def test_use_access_token(
    client: TestClient, superuser_token_headers: dict[str, str]
) -> None:
    r = client.post(
        "/login/test-token",
        headers=superuser_token_headers,
    )
    result = r.json()
    assert r.status_code == 200
    assert "email" in result


def test_device_initiate(client: TestClient) -> None:
    r = client.post("/login/device")
    assert r.status_code == 200
    data = r.json()
    assert "device_code" in data
    assert "verification_uri" in data
    assert data["verification_uri"].endswith(
        f"?device_code={data['device_code']}"
    )
    assert data["expires_in"] > 0
    assert data["interval"] > 0


def test_device_token_pending(client: TestClient, db: Session) -> None:
    auth_request = DeviceAuth(
        device_code="pending-device-code",
        expires=utcnow() + timedelta(minutes=5),
    )
    db.add(auth_request)
    db.commit()
    r = client.post(
        "/login/device/token",
        json={"device_code": auth_request.device_code},
    )
    assert r.status_code == 202
    assert r.json() == {"detail": "Authorization pending"}


def test_device_token_expired(client: TestClient, db: Session) -> None:
    auth_request = DeviceAuth(
        device_code="expired-device-code",
        expires=utcnow() - timedelta(minutes=1),
    )
    db.add(auth_request)
    db.commit()
    r = client.post(
        "/login/device/token",
        json={"device_code": auth_request.device_code},
    )
    assert r.status_code == 400


def test_device_authorize_and_token(
    client: TestClient,
    db: Session,
    superuser_token_headers: dict[str, str],
) -> None:
    # Initiate
    r = client.post("/login/device")
    assert r.status_code == 200
    device_code = r.json()["device_code"]
    # Authorize (requires auth)
    r = client.post(
        "/login/device/authorize",
        json={"device_code": device_code},
        headers=superuser_token_headers,
    )
    assert r.status_code == 200
    assert r.json() == {"message": "CLI access authorized"}
    # Poll for token — should now succeed
    r = client.post(
        "/login/device/token",
        json={"device_code": device_code},
    )
    assert r.status_code == 200
    data = r.json()
    assert "access_token" in data
    assert data["access_token"]
    assert "refresh_token" in data
    assert data["refresh_token"]
    assert "expires_in" in data
    assert data["expires_in"] > 0
    # Row should be deleted — second poll returns 404
    r = client.post(
        "/login/device/token",
        json={"device_code": device_code},
    )
    assert r.status_code == 404


def test_device_authorize_requires_auth(
    client: TestClient, db: Session
) -> None:
    auth_request = DeviceAuth(
        device_code="unauthed-device-code",
        expires=utcnow() + timedelta(minutes=5),
    )
    db.add(auth_request)
    db.commit()
    r = client.post(
        "/login/device/authorize",
        json={"device_code": auth_request.device_code},
    )
    assert r.status_code == 401


def test_device_authorize_expired(
    client: TestClient,
    db: Session,
    superuser_token_headers: dict[str, str],
) -> None:
    auth_request = DeviceAuth(
        device_code="expired-auth-code",
        expires=utcnow() - timedelta(minutes=1),
    )
    db.add(auth_request)
    db.commit()
    r = client.post(
        "/login/device/authorize",
        json={"device_code": auth_request.device_code},
        headers=superuser_token_headers,
    )
    assert r.status_code == 400


@pytest.mark.skip(reason="Password reset not supported with GitHub-only auth")
def test_recovery_password(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    with (
        patch("app.config.settings.SMTP_HOST", "smtp.example.com"),
        patch("app.config.settings.SMTP_USER", "admin@example.com"),
    ):
        email = "test@example.com"
        r = client.post(
            f"/password-recovery/{email}",
            headers=normal_user_token_headers,
        )
        assert r.status_code == 200
        assert r.json() == {"message": "Password recovery email sent"}


@pytest.mark.skip(reason="Password reset not supported with GitHub-only auth")
def test_recovery_password_user_not_exits(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    email = "jVgQr@example.com"
    r = client.post(
        f"/password-recovery/{email}",
        headers=normal_user_token_headers,
    )
    assert r.status_code == 404


def test_reset_password(client: TestClient, db: Session) -> None:
    import jwt

    user = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"reset-{uuid.uuid4().hex[:8]}@example.com",
            password="old-password",
        ),
    )
    token = generate_password_reset_token(user.email, user.hashed_password)
    # Tokens for other purposes, or without one, are refused
    unbound = jwt.encode(
        {"sub": user.email, "exp": utcnow() + timedelta(hours=1)},
        settings.SECRET_KEY,
        algorithm="HS256",
    )
    for other in [
        unbound,
        generate_email_verification_token(user.id, user.email),
    ]:
        r = client.post(
            "/reset-password/",
            json={"new_password": "other-password", "token": other},
        )
        assert r.status_code == 400
    # A reset link works once, since the password it was issued against
    # changes, and the email is matched ignoring case
    token = generate_password_reset_token(
        user.email.upper(), user.hashed_password
    )
    for status, new_password in [(200, "new-password"), (400, "again-pw")]:
        r = client.post(
            "/reset-password/",
            json={"new_password": new_password, "token": token},
        )
        assert r.status_code == status, r.text
    db.refresh(user)
    assert verify_password("new-password", user.hashed_password)


@pytest.mark.skip(reason="Password reset not supported with GitHub-only auth")
def test_reset_password_invalid_token(
    client: TestClient, superuser_token_headers: dict[str, str]
) -> None:
    data = {"new_password": "changethis", "token": "invalid"}
    r = client.post(
        "/reset-password/",
        headers=superuser_token_headers,
        json=data,
    )
    response = r.json()
    assert "detail" in response
    assert r.status_code == 400
    assert response["detail"] == "Invalid token"


class _FakeGoogleResp:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        return self._payload


def test_login_with_google_creates_github_less_user(
    client: TestClient, db: Session
) -> None:
    email = f"g-{uuid.uuid4().hex[:8]}@example.com"
    with (
        patch(
            "app.api.routes.login.requests.post",
            return_value=_FakeGoogleResp(
                200, {"access_token": "ya29.fake", "refresh_token": "r"}
            ),
        ),
        patch(
            "app.api.routes.login.requests.get",
            return_value=_FakeGoogleResp(
                200,
                {"email": email, "email_verified": True, "name": "G User"},
            ),
        ),
        patch("app.api.routes.login.users.save_google_token"),
    ):
        r = client.post(
            "/login/google",
            json={
                "code": "auth-code",
                "redirect_uri": "http://localhost:5173/auth/google",
            },
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["access_token"]
    assert body["refresh_token"]
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None
    # Signed up via Google -> no linked GitHub account.
    assert user.account.github_name is None
    # Google only reports verified addresses, so the email is verified
    assert user.email_verified is True


def test_login_with_google_recovers_unverified_account(
    client: TestClient, db: Session
) -> None:
    # Someone registers another person's address, which isn't checked, and
    # links their own GitHub account to get back in later
    email = f"squat-{uuid.uuid4().hex[:8]}@example.com"
    github_name = f"squatter-{uuid.uuid4().hex[:8]}"
    user = users.create_user(
        session=db,
        user_create=UserCreate(email=email, password="squatter-password"),
    )
    users.link_github_account(
        session=db, user=user, github_username=github_name
    )
    users.save_github_token(
        session=db,
        user=user,
        github_resp={
            "access_token": "gho_squatter",
            "refresh_token": "ghr_squatter",
            "expires_in": 3600,
            "refresh_token_expires_in": 3600,
        },
    )
    assert user.email_verified is False
    # Along with tokens and a CLI login they made
    db.add(
        UserToken(
            user_id=user.id,
            expires=utcnow() + timedelta(days=1),
            is_active=True,
            selector=uuid.uuid4().hex[:16],
            hashed_verifier=uuid.uuid4().hex,
        )
    )
    device_code = f"squat-{uuid.uuid4().hex}"
    db.add(
        DeviceAuth(
            device_code=device_code,
            expires=utcnow() + timedelta(minutes=5),
            user_id=user.id,
        )
    )
    db.commit()
    # Its owner signing in with Google takes it back, GitHub link included
    with (
        patch(
            "app.api.routes.login.requests.post",
            return_value=_FakeGoogleResp(
                200, {"access_token": "ya29.fake", "refresh_token": "r"}
            ),
        ),
        patch(
            "app.api.routes.login.requests.get",
            return_value=_FakeGoogleResp(
                200, {"email": email, "email_verified": True, "name": "Owner"}
            ),
        ),
        patch("app.api.routes.login.users.save_google_token"),
    ):
        r = client.post(
            "/login/google",
            json={
                "code": "auth-code",
                "redirect_uri": "http://localhost:5173/auth/google",
            },
        )
    assert r.status_code == 200, r.text
    db.expire_all()
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None
    assert user.account.github_name is None
    assert not [c for c in user.external_credentials if c.provider == "github"]
    assert (
        users.get_user_by_github_username(
            session=db, github_username=github_name
        )
        is None
    )
    assert not verify_password("squatter-password", user.hashed_password)
    # Deleted, so they can't be turned back on
    tokens = db.exec(select(UserToken).where(UserToken.user_id == user.id))
    assert tokens.all() == []
    r = client.post("/login/device/token", json={"device_code": device_code})
    assert r.status_code == 404
    # An account made through GitHub before emails were checked keeps all
    # of it, since its GitHub account verified the address
    email = f"gh-old-{uuid.uuid4().hex[:8]}@example.com"
    github_name = f"gh-old-{uuid.uuid4().hex[:8]}"
    user = users.create_user(
        session=db,
        user_create=UserCreate(email=email, password="owner-password"),
    )
    users.link_github_account(
        session=db, user=user, github_username=github_name
    )
    users.save_github_token(
        session=db,
        user=user,
        github_resp={
            "access_token": "gho_owner",
            "refresh_token": "ghr_owner",
            "expires_in": 3600,
            "refresh_token_expires_in": 3600,
        },
    )
    assert user.email_verified is False

    def api_get(url, *args, **kwargs):
        if url.endswith("/user/emails"):
            assert kwargs["headers"]["Authorization"] == "Bearer gho_owner"
            return _FakeGoogleResp(
                200, [{"email": email.upper(), "verified": True}]
            )
        return _FakeGoogleResp(
            200, {"email": email, "email_verified": True, "name": "Owner"}
        )

    with (
        patch(
            "app.api.routes.login.requests.post",
            return_value=_FakeGoogleResp(
                200, {"access_token": "ya29.fake", "refresh_token": "r"}
            ),
        ),
        patch("app.api.routes.login.requests.get", side_effect=api_get),
        patch("app.api.routes.login.users.save_google_token"),
    ):
        r = client.post(
            "/login/google",
            json={
                "code": "auth-code",
                "redirect_uri": "http://localhost:5173/auth/google",
            },
        )
    assert r.status_code == 200, r.text
    db.expire_all()
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None
    assert user.email_verified_at is not None
    assert user.account.github_name == github_name
    assert [c for c in user.external_credentials if c.provider == "github"]
    assert verify_password("owner-password", user.hashed_password)


def test_login_with_google_requires_verified_email(client: TestClient) -> None:
    with (
        patch(
            "app.api.routes.login.requests.post",
            return_value=_FakeGoogleResp(200, {"access_token": "ya29.fake"}),
        ),
        patch(
            "app.api.routes.login.requests.get",
            return_value=_FakeGoogleResp(
                200, {"email": "x@example.com", "email_verified": False}
            ),
        ),
    ):
        r = client.post(
            "/login/google",
            json={"code": "c", "redirect_uri": "http://localhost:5173/x"},
        )
    assert r.status_code == 400


class _FakeGitHubResp:
    """Stands in for both the token exchange (.text) and the API (.json())."""

    def __init__(self, status_code: int, payload=None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        return self._payload


def _github_login(
    client: TestClient,
    username: str,
    emails: list[dict],
    analytics_consent: bool | None = None,
    github_id: int | None = None,
    logins_by_id: dict[int, str] | None = None,
) -> Response:
    """Drive POST /login/github with GitHub's responses stubbed out."""

    # One dispatcher for every GitHub call the flow makes. The route module
    # and app.github share the same imported `requests`, so patching it in
    # two places would just leave the last patch standing.
    def api_get(url, *args, **kwargs):
        if "login/oauth/access_token" in url:
            return _FakeGitHubResp(200, text="access_token=gho_fake&scope=")
        if url.endswith("/user/emails"):
            return _FakeGitHubResp(200, emails)
        if url.endswith("/user"):
            # A token someone linked their account with before
            token = kwargs["headers"]["Authorization"].split()[1]
            if token.startswith("gho_id"):
                return _FakeGitHubResp(
                    200, {"id": int(token.removeprefix("gho_id"))}
                )
            return _FakeGitHubResp(
                200,
                {
                    "id": github_id or zlib.crc32(username.encode()),
                    "login": username,
                    "email": None,
                    "name": "GH User",
                },
            )
        if "/user/" in url and logins_by_id is not None:
            login = logins_by_id.get(int(url.rsplit("/", 1)[1]))
            return _FakeGitHubResp(200 if login else 404, {"login": login})
        raise AssertionError(f"unexpected URL: {url}")

    with (
        patch("app.api.routes.login.requests.get", side_effect=api_get),
        patch("app.api.routes.login.users.save_github_token"),
    ):
        return client.post(
            "/login/github",
            json={
                "code": "auth-code",
                "redirect_uri": "http://localhost:5173/login",
                "analytics_consent": analytics_consent,
            },
        )


def test_login_with_github_matches_account_by_id(
    client: TestClient, db: Session
) -> None:
    suffix = uuid.uuid4().hex[:8]
    base_id = uuid.uuid4().int % 10**12

    def sign_in(
        username: str, email: str, n: int, **kwargs: Any
    ) -> tuple[int, User | None]:
        r = _github_login(
            client,
            username + suffix,
            [
                {
                    "email": f"{email}-{suffix}@example.com",
                    "primary": True,
                    "verified": True,
                }
            ],
            github_id=base_id + n,
            **kwargs,
        )
        if r.status_code != 200:
            return r.status_code, None
        db.expire_all()
        payload = jwt.decode(
            r.json()["access_token"], options={"verify_signature": False}
        )
        return 200, db.get(User, uuid.UUID(payload["sub"]))

    # Someone who renames their GitHub account, even with a new email there,
    # is still themselves
    _, first = sign_in("one", "one", 1)
    assert first is not None and first.account.github_id == base_id + 1
    _, renamed = sign_in("two", "new", 1)
    assert renamed is not None and renamed.id == first.id
    assert renamed.account.github_name == f"two{suffix}"
    # Whoever has their username next is someone else, whether or not they've
    # signed in since renaming
    for n, name in [(2, "one"), (3, "two")]:
        _, user = sign_in(
            name, f"user{n}", n, logins_by_id={base_id + 1: f"three{suffix}"}
        )
        assert user is not None and user.id != first.id
        assert user.account.github_name == f"{name}{suffix}"
    db.refresh(first)
    assert first.account.github_name == f"three{suffix}"
    # Unless what it's now called can't be found
    status, _ = sign_in("three", "user4", 4, logins_by_id={})
    assert status == 409
    # An account linked before IDs were saved is confirmed by its email or
    # the token it was linked with
    for n, email, is_verified, token_id, expected in [
        (5, "old5", True, None, 200),
        (6, "other", True, None, 400),
        (7, "other7", False, 7, 200),
        (8, "other8", False, 9, None),
        # Anyone can sign up with an email that isn't theirs
        (10, "old10", False, None, 400),
    ]:
        old = users.create_user(
            session=db,
            user_create=UserCreate(
                email=f"old{n}-{suffix}@example.com",
                password="testpassword123",
                account_name=f"old{n}{suffix}",
                github_username=f"old{n}{suffix}",
            ),
        )
        if is_verified:
            users.mark_email_verified(session=db, user=old)
        if token_id is not None:
            users.save_github_token(
                session=db,
                user=old,
                github_resp={
                    "access_token": f"gho_id{base_id + token_id}",
                    "refresh_token": "ghr_x",
                    "expires_in": 36000,
                    "refresh_token_expires_in": 36000,
                },
            )
        status, user = sign_in(
            f"old{n}", email, n, logins_by_id={base_id + 9: f"moved{suffix}"}
        )
        db.refresh(old)
        if expected is None:
            assert user is not None and user.id != old.id
            assert old.account.github_id == base_id + 9
            assert old.account.github_name == f"moved{suffix}"
            continue
        assert status == expected, n
        if expected == 200:
            assert user is not None and user.id == old.id
            assert old.account.github_id == base_id + n
    # One that can't be confirmed doesn't stop someone who's known from
    # taking its username
    status, user = sign_in("old6", "user2", 2)
    assert status == 200
    assert user is not None and user.account.github_id == base_id + 2
    assert user.account.github_name == f"old6{suffix}"


def test_login_with_github_reports_signup_when_consent_came_along(
    client: TestClient, db: Session
) -> None:
    email = f"ghc-{uuid.uuid4().hex[:8]}@example.com"
    username = f"ghc{uuid.uuid4().hex[:6]}"
    emails = [{"email": email, "primary": True, "verified": True}]
    with patch.object(mixpanel.mp, "track") as mp_track:
        r = _github_login(client, username, emails, analytics_consent=True)
        assert r.status_code == 200, r.text
        r = _github_login(client, username, emails)
        assert r.status_code == 200, r.text
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None
    assert user.analytics_consent is True
    events = [
        (c.kwargs["event_name"], c.kwargs["properties"])
        for c in mp_track.call_args_list
    ]
    assert events == [
        ("Signed up", {"provider": "github"}),
        ("Logged in", {"provider": "github", "first": True}),
        ("Logged in", {"provider": "github", "first": False}),
    ]


def test_login_with_github_reports_nothing_without_consent(
    client: TestClient, db: Session
) -> None:
    email = f"ghn-{uuid.uuid4().hex[:8]}@example.com"
    username = f"ghn{uuid.uuid4().hex[:6]}"
    with patch.object(mixpanel.mp, "track") as mp_track:
        r = _github_login(
            client,
            username,
            [{"email": email, "primary": True, "verified": True}],
        )
    assert r.status_code == 200, r.text
    mp_track.assert_not_called()
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None
    assert user.analytics_consent is None


def test_login_with_github_links_to_existing_account(
    client: TestClient, db: Session
) -> None:
    """A Google-first user signing in with GitHub gets one account, not two."""
    email = f"gh-{uuid.uuid4().hex[:8]}@example.com"
    existing = users.create_user(
        session=db,
        user_create=UserCreate(email=email, password="testpassword123"),
    )
    # Created through Google, which is what proves the address is theirs.
    users.save_google_token(
        session=db,
        user=existing,
        google_resp={
            "access_token": "ya29.x",
            "refresh_token": "r",
            "expires_in": 3600,
        },
        verified_email=email,
    )
    assert existing.account.github_name is None
    original_name = existing.account.name
    username = f"ghuser{uuid.uuid4().hex[:6]}"
    # An unverified address proves nothing about who owns it, so it can't be
    # what attaches a GitHub identity to an account that already exists.
    r = _github_login(
        client,
        username,
        [{"email": email, "primary": True, "verified": False}],
    )
    assert r.status_code == 400, r.text
    db.refresh(existing)
    assert existing.account.github_name is None
    # Verified, and the account is claimed rather than duplicated.
    r = _github_login(
        client, username, [{"email": email, "primary": True, "verified": True}]
    )
    assert r.status_code == 200, r.text
    assert r.json()["access_token"]
    db.refresh(existing)
    assert existing.account.github_name == username
    # Account names are immutable (storage paths and URLs hang off them),
    # so the GitHub name is recorded alongside rather than adopted.
    assert existing.account.name == original_name
    # GitHub vouched for the address, so it counts as verified now
    assert existing.email_verified_at is not None
    # Exactly one user still holds that email -- the duplicate insert this
    # guards against used to surface as a 500.
    assert len(db.exec(select(User).where(User.email == email)).all()) == 1
    # Signing in again resolves by GitHub username and changes nothing.
    r = _github_login(
        client, username, [{"email": email, "primary": True, "verified": True}]
    )
    assert r.status_code == 200, r.text
    # A different GitHub identity claiming the same email is refused, since
    # joining them would move the account's repos to another GitHub owner.
    r = _github_login(
        client,
        f"other{uuid.uuid4().hex[:6]}",
        [{"email": email, "primary": True, "verified": True}],
    )
    assert r.status_code == 400, r.text


def test_login_with_github_refuses_unproven_email_match(
    client: TestClient, db: Session
) -> None:
    """A password account is never handed to whoever shows up with its email.

    Password signup doesn't verify the address, so an account under the
    victim's email may be the attacker's, parked there to collect the
    victim's GitHub identity and token the first time they sign in that way.
    """
    email = f"pw-{uuid.uuid4().hex[:8]}@example.com"
    existing = users.create_user(
        session=db,
        user_create=UserCreate(email=email, password="testpassword123"),
    )
    original_name = existing.account.name
    username = f"ghpw{uuid.uuid4().hex[:6]}"
    verified = [{"email": email, "primary": True, "verified": True}]
    r = _github_login(client, username, verified)
    assert r.status_code == 400, r.text
    # The message points at the path that is safe: prove you hold the
    # account by signing in to it, then connect GitHub from there.
    assert "email and password" in r.json()["detail"]
    assert "settings" in r.json()["detail"]
    db.refresh(existing)
    assert existing.account.github_name is None
    assert existing.account.name == original_name
    # No second user was created for the GitHub identity either.
    assert len(db.exec(select(User).where(User.email == email)).all()) == 1
    # A Google account connected from settings is any Google account, so it
    # says nothing about this email and doesn't unlock the link.
    users.save_google_token(
        session=db,
        user=existing,
        google_resp={
            "access_token": "ya29.x",
            "refresh_token": "r",
            "expires_in": 3600,
        },
    )
    r = _github_login(client, username, verified)
    assert r.status_code == 400, r.text
    db.refresh(existing)
    assert existing.account.github_name is None
    # Nor does one Google vouched for under a different address.
    users.save_google_token(
        session=db,
        user=existing,
        google_resp={
            "access_token": "ya29.x",
            "refresh_token": "r",
            "expires_in": 3600,
        },
        verified_email=f"other-{email}",
    )
    r = _github_login(client, username, verified)
    assert r.status_code == 400, r.text
    # Once Google has vouched for this address, the match is evidence.
    users.save_google_token(
        session=db,
        user=existing,
        google_resp={
            "access_token": "ya29.x",
            "refresh_token": "r",
            "expires_in": 3600,
        },
        verified_email=email.upper(),
    )
    r = _github_login(client, username, verified)
    assert r.status_code == 200, r.text
    db.refresh(existing)
    assert existing.account.github_name == username
    # A later Google save that doesn't know the address keeps the proof
    # rather than clearing it.
    users.save_google_token(
        session=db,
        user=existing,
        google_resp={
            "access_token": "ya29.x",
            "refresh_token": "r",
            "expires_in": 3600,
        },
    )
    assert users.email_is_verified(session=db, user=existing)


def test_login_with_github_creates_user_for_a_new_email(
    client: TestClient, db: Session
) -> None:
    email = f"new-{uuid.uuid4().hex[:8]}@example.com"
    username = f"ghnew{uuid.uuid4().hex[:6]}"
    r = _github_login(
        client, username, [{"email": email, "primary": True, "verified": True}]
    )
    assert r.status_code == 200, r.text
    user = users.get_user_by_email(session=db, email=email)
    assert user is not None
    assert user.account.github_name == username
    # A GitHub account named for one of the hub's pages is refused
    reserved_email = f"reserved-{uuid.uuid4().hex[:8]}@example.com"
    r = _github_login(
        client,
        "Privacy",
        [{"email": reserved_email, "primary": True, "verified": True}],
    )
    assert r.status_code == 403
    assert "reserved" in r.json()["detail"]
    assert users.get_user_by_email(session=db, email=reserved_email) is None
    # A GitHub username already taken as an account name doesn't block the
    # signup; the account name gets a suffix instead.
    other_email = f"new2-{uuid.uuid4().hex[:8]}@example.com"
    r = _github_login(
        client,
        username,
        [{"email": other_email, "primary": True, "verified": True}],
    )
    # Same GitHub username, different email: resolved by username, so it logs
    # in as the first user rather than making another.
    assert r.status_code == 200, r.text
    assert users.get_user_by_email(session=db, email=other_email) is None
    # An account whose address GitHub hadn't verified yet is verified once
    # GitHub has
    email = f"later-{uuid.uuid4().hex[:8]}@example.com"
    username = f"ghlater{uuid.uuid4().hex[:6]}"
    for verified in [False, True]:
        r = _github_login(
            client,
            username,
            [{"email": email, "primary": True, "verified": verified}],
        )
        assert r.status_code == 200, r.text
        user = users.get_user_by_email(session=db, email=email)
        assert user is not None
        db.refresh(user)
        assert user.email_verified is verified


def test_login_with_github_keeps_account_name_when_projects_exist(
    client: TestClient, db: Session
) -> None:
    """A rename would break every URL and DVC remote pointing at the old name."""
    from app.models import Project

    email = f"named-{uuid.uuid4().hex[:8]}@example.com"
    existing = users.create_user(
        session=db,
        user_create=UserCreate(email=email, password="testpassword123"),
    )
    users.save_google_token(
        session=db,
        user=existing,
        google_resp={
            "access_token": "ya29.x",
            "refresh_token": "r",
            "expires_in": 3600,
        },
        verified_email=email,
    )
    original_name = existing.account.name
    db.add(
        Project(
            name=f"proj-{uuid.uuid4().hex[:8]}",
            title="An existing project",
            git_repo_url=f"https://github.com/someone/thing-{uuid.uuid4().hex[:8]}",
            owner_account_id=existing.account.id,
            owner_account=existing.account,
        )
    )
    db.commit()
    username = f"ghkeep{uuid.uuid4().hex[:6]}"
    r = _github_login(
        client, username, [{"email": email, "primary": True, "verified": True}]
    )
    assert r.status_code == 200, r.text
    db.refresh(existing)
    # Linked, but the name the project's URL uses is left alone.
    assert existing.account.github_name == username
    assert existing.account.name == original_name


def test_login_with_github_token_refuses_app_installation_tokens(
    client: TestClient,
) -> None:
    # A repo-scoped installation token, which a linked machine's sessions
    # get, can't read GitHub's /user, so it can't be traded for a login
    class Forbidden:
        status_code = 403

        def json(self) -> dict[str, str]:
            return {"message": "Resource not accessible by integration"}

    with patch(
        "app.api.routes.login.requests.get", return_value=Forbidden()
    ) as get:
        r = client.post(
            "/login/github-token", headers={"Authorization": "Bearer ghs_x"}
        )
    assert r.status_code == 401
    assert get.call_args.args[0] == "https://api.github.com/user"


def test_login_with_github_oidc(client: TestClient, db: Session) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    jwk["kid"] = "test-key"

    class Jwks:
        status_code = 200

        def json(self) -> dict[str, list[dict[str, Any]]]:
            return {"keys": [jwk]}

    def get_jwks(url: str, *args: Any, **kwargs: Any) -> Any:
        if "api.github.com/user/" in url:
            return _FakeGitHubResp(200, {"login": f"moved{suffix}"})
        if url.endswith(f"api.github.com/users/{org_name}"):
            return _FakeGitHubResp(
                200, {"id": org_github_id, "created_at": org_created_at}
            )
        if url.endswith("/installation"):
            return _FakeGitHubResp(404, {})
        if "api.github.com/repos/" in url:
            if github_status is None:
                raise requests.ConnectionError
            auth = (kwargs.get("headers") or {}).get("Authorization")
            if needed_token and auth != f"Bearer {needed_token}":
                return _FakeGitHubResp(404, {})
            return _FakeGitHubResp(
                github_status, {"default_branch": default_branch}
            )
        assert url.endswith("/.well-known/jwks"), url
        return Jwks()

    def login_from(
        actor: str,
        repository: str,
        event_name: str = "pull_request",
        actor_id: int | None = None,
        ref: str | None = None,
        repository_id: int | None = None,
        owner_id: int | None = None,
    ) -> Response:
        owner = repository.split("/")[0].lower()
        if owner_id is None:
            owner_id = (
                org_github_id
                if owner == org_name
                else zlib.crc32(owner.encode())
            )
        if ref is None:
            ref = (
                "refs/pull/1/merge"
                if event_name == "pull_request"
                else "refs/heads/main"
            )
        claims = {
            "ref": ref,
            "iss": "https://token.actions.githubusercontent.com",
            "aud": settings.DOMAIN,
            "exp": utcnow() + timedelta(minutes=5),
            "repository": repository,
            "repository_owner": repository.split("/")[0],
            "repository_owner_id": str(owner_id),
            "actor": actor,
            "actor_id": str(actor_id or zlib.crc32(actor.encode())),
            "event_name": event_name,
            "workflow": "Run pipeline",
        }
        if repository_id is not None:
            claims["repository_id"] = str(repository_id)
        oidc_token = jwt.encode(
            claims, key, algorithm="RS256", headers={"kid": "test-key"}
        )
        with patch("app.api.routes.login.requests.get", side_effect=get_jwks):
            return client.post(
                "/login/github-oidc",
                headers={"Authorization": f"Bearer {oidc_token}"},
            )

    github_status: int | None = 200
    default_branch = "main"
    needed_token: str | None = None
    org_github_id = 100
    org_created_at = "2020-01-01T00:00:00Z"

    def make_user(prefix: str) -> User:
        user = users.create_user(
            session=db,
            user_create=UserCreate(
                email=f"{prefix}-{suffix}@example.com",
                password="testpassword123",
                account_name=f"{prefix}{suffix}",
                github_username=f"{prefix}{suffix}",
            ),
        )
        user.account.github_id = zlib.crc32(f"{prefix}{suffix}".encode())
        db.add(user.account)
        db.commit()
        return user

    def add_project(owner: Account, **kwargs: Any) -> Project:
        project = Project(
            title="Project",
            owner_account_id=owner.id,
            is_public=False,
            **kwargs,
        )
        db.add(project)
        db.commit()
        db.refresh(project)
        return project

    # An org's private project, in a repo whose URL is cased differently
    # from the token's claim, with a subproject in the same repo
    suffix = uuid.uuid4().hex[:8]
    org_name = f"org{suffix}"
    org = Org(
        account=Account(
            name=org_name, display_name="Org", github_name=org_name
        )
    )
    db.add(org)
    db.commit()
    repo_url = f"https://github.com/Org{suffix}/proj"
    project = add_project(org.account, name="proj", git_repo_url=repo_url)
    add_project(
        org.account,
        subproject_name="notes",
        git_repo_url=repo_url,
        path="notes",
        superproject_id=project.id,
    )
    # Collaborators on GitHub who aren't in the org on the hub, one who
    # can write and one who can only read
    writer = make_user("writer")
    writer.full_name = "A Writer"
    reader = make_user("reader")
    for user, level in ((writer, "write"), (reader, "read")):
        db.add(
            UserProjectAccess(
                user_id=user.id, project_id=project.id, github_access=level
            )
        )
    db.commit()
    # The writer's own projects: one in another repo, which has the org's
    # repo as a submodule, and one in a folder of the org's repo
    own = add_project(
        writer.account,
        name="mine",
        git_repo_url=f"https://github.com/writer{suffix}/mine",
    )
    add_project(
        writer.account,
        subproject_name="data",
        git_repo_url=repo_url,
        superproject_id=own.id,
    )
    add_project(
        writer.account, name="analysis", git_repo_url=repo_url, path="analysis"
    )
    # And someone else's public project
    other = make_user("other")
    add_project(
        other.account,
        name="public",
        git_repo_url=f"https://github.com/other{suffix}/public",
    ).is_public = True
    db.commit()
    repository = f"org{suffix}/proj"
    # Someone with no account gets nothing
    r = login_from(f"nobody{suffix}", repository)
    assert r.status_code == 404
    # Nor does a reader
    r = login_from(f"reader{suffix}", repository)
    assert r.status_code == 403
    assert "needs write access" in r.json()["detail"]
    # Nor a writer whose run is of code someone else wrote
    for event_name in ("issue_comment", "pull_request_target", "workflow_run"):
        r = login_from(f"writer{suffix}", repository, event_name)
        assert r.status_code == 403, event_name
    # But a writer's own run gets a token bound to the org's project, even on
    # the default branch
    for event_name in ("push", "workflow_dispatch"):
        r = login_from(f"writer{suffix}", repository, event_name)
        assert r.status_code == 200, r.text
        payload = jwt.decode(
            r.json()["access_token"], options={"verify_signature": False}
        )
        assert payload["project_ids"] == [str(project.id)], event_name
    r = login_from(f"writer{suffix}", repository)
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]
    payload = jwt.decode(token, options={"verify_signature": False})
    assert payload["github_repo"] == repository
    assert payload["project_ids"] == [str(project.id)]
    headers = {"Authorization": f"Bearer {token}"}
    # Which reads it and its subproject in the same repo
    r = client.get(f"/projects/{org_name}/proj", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["current_user_access"] == "write"
    r = client.get(f"/projects/{org_name}/proj~notes", headers=headers)
    assert r.status_code == 200, r.text
    # Pulls and pushes its DVC objects, here finding none
    fs = MagicMock()
    fs.exists.return_value = False
    with patch("app.api.routes.projects.dvc.get_object_fs", return_value=fs):
        r = client.get(
            f"/projects/{org_name}/proj/dvc/files/md5/ab/{'c' * 30}",
            headers=headers,
        )
    assert r.status_code == 404, r.text
    # And reports a push
    r = client.post(
        f"/projects/{org_name}/proj/events/push",
        headers=headers,
        json={"targets": ["dvc"]},
    )
    assert r.status_code == 200, r.text
    # And says whose it is, without their email, name, or plan
    r = client.get("/user", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["github_username"] == f"writer{suffix}"
    assert r.json()["full_name"] is None
    assert r.json()["subscription"] is None
    assert writer.email not in r.text
    # But it works for nothing else, e.g., other routes for the project,
    # some of which reach beyond it, or anything that isn't a project
    refused = [
        client.post(
            f"/projects/{org_name}/proj/misc", headers=headers, json={}
        ),
        client.patch("/user", headers=headers, json={"full_name": "New"}),
        client.get("/user/github-token", headers=headers),
        client.post(
            "/user/tokens",
            headers=headers,
            json={"expires_days": 7, "scope": "dvc", "description": "test"},
        ),
    ]
    for r in refused:
        assert r.status_code == 403, r.url
        assert repository in r.json()["detail"], r.url
    # Where signing in is optional, it's as if there were no token, so private
    # projects are refused, including the writer's own, even in the same
    # repo, and a public one isn't
    for path in (
        f"{org_name}/proj/pipeline",
        f"writer{suffix}/mine",
        f"writer{suffix}/mine~data",
        f"writer{suffix}/analysis",
    ):
        r = client.get(f"/projects/{path}", headers=headers)
        assert r.status_code == 403, path
    r = client.get(f"/projects/other{suffix}/public", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["current_user_access"] == "read"
    # A run in the writer's own repo gets a token for everything if it's of
    # the default branch, and otherwise one bound to their project there

    def get_project_ids(r: Response) -> list[str] | None:
        assert r.status_code == 200, r.text
        payload = jwt.decode(
            r.json()["access_token"], options={"verify_signature": False}
        )
        ids: list[str] | None = payload.get("project_ids")
        return ids

    branch = "refs/heads/feature"
    bound = [str(own.id)]
    for event_name, event_ref, expected in [
        ("push", None, None),
        ("workflow_dispatch", None, None),
        ("schedule", None, bound),
        ("push", branch, bound),
        ("push", "refs/tags/main", bound),
        ("push", "refs/heads/refs/heads/main", bound),
        ("workflow_dispatch", branch, bound),
        ("pull_request", None, bound),
        ("issue_comment", None, bound),
        ("pull_request_target", None, bound),
    ]:
        r = login_from(
            f"writer{suffix}",
            f"writer{suffix}/mine",
            event_name,
            ref=event_ref,
        )
        assert get_project_ids(r) == expected, (event_name, event_ref)
    # Or if GitHub can't say which it is
    for github_status in (503, None):
        r = login_from(f"writer{suffix}", f"writer{suffix}/mine", "push")
        assert get_project_ids(r) == bound
    github_status = 200
    # Which can be one other than main
    default_branch = "trunk"
    for event_ref, expected in [
        ("refs/heads/trunk", None),
        ("refs/heads/main", bound),
    ]:
        r = login_from(
            f"writer{suffix}", f"writer{suffix}/mine", "push", ref=event_ref
        )
        assert get_project_ids(r) == expected, event_ref
    default_branch = "main"
    # In a private repo, it takes the user's GitHub token or the app's
    for needed_token, expected in [
        ("user-token", None),
        ("app-token", None),
        ("other-token", bound),
    ]:
        with (
            patch("app.users.get_github_token", return_value="user-token"),
            patch(
                "app.github.get_app_installation_token",
                return_value="app-token",
            ),
        ):
            r = login_from(f"writer{suffix}", f"writer{suffix}/mine", "push")
        assert get_project_ids(r) == expected, needed_token
    needed_token = None
    # Or without the user's, if it can't be read
    with patch("app.users.get_github_token", side_effect=ValueError):
        r = login_from(f"writer{suffix}", f"writer{suffix}/mine", "push")
    assert get_project_ids(r) is None
    # It's found by its ID if the repo's been renamed since
    new_repo = f"writer{suffix}/new"
    r = login_from(f"writer{suffix}", new_repo, repository_id=5)
    assert get_project_ids(r) == []
    own.github_repo_id = 5
    db.add(own)
    db.commit()
    r = login_from(f"writer{suffix}", new_repo, repository_id=5)
    assert get_project_ids(r) == bound
    r = login_from(f"writer{suffix}", f"writer{suffix}/mine", "push")
    token = r.json()["access_token"]
    r = client.get("/user", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert r.json()["email"] == writer.email
    # As does an org member's in the org's, if it's of their own code on the
    # default branch, while others, e.g., scheduled ones, get one bound to its
    # project there
    member = make_user("member")
    db.add(UserOrgMembership(user=member, org=org, role_id=ROLE_IDS["read"]))
    db.add(
        UserProjectAccess(
            user_id=member.id, project_id=project.id, github_access="write"
        )
    )
    db.commit()
    for event_name, event_ref, is_bound in [
        ("push", None, False),
        ("workflow_dispatch", None, False),
        ("push", branch, True),
        ("workflow_dispatch", branch, True),
        ("pull_request", None, True),
        ("schedule", None, True),
        ("issue_comment", None, True),
    ]:
        r = login_from(
            f"member{suffix}", repository, event_name, ref=event_ref
        )
        assert get_project_ids(r) == (
            [str(project.id)] if is_bound else None
        ), (event_name, event_ref)
    # Which is good for no project in a repo with none
    other_repository = f"{repository}-other"
    r = login_from(f"member{suffix}", other_repository, "pull_request")
    assert get_project_ids(r) == []
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = client.get("/user", headers=headers)
    assert r.status_code == 200, r.text
    dvc_file = f"dvc/files/md5/ab/{'c' * 30}"
    r = client.get(f"/projects/{org_name}/proj/{dvc_file}", headers=headers)
    assert r.status_code == 403
    # Though it can pull from a public one, as anyone can, but not push
    public_url = f"/projects/other{suffix}/public/{dvc_file}"
    with patch("app.api.routes.projects.dvc.get_object_fs", return_value=fs):
        r = client.get(public_url, headers=headers)
    assert r.status_code == 404, r.text
    r = client.post(public_url, headers=headers, content=b"x")
    assert r.status_code == 403
    r = login_from(f"member{suffix}", other_repository, "push")
    assert r.status_code == 200, r.text
    # The org is known by its GitHub ID, saved if it wasn't yet, so it can be
    # renamed, and another with the name isn't it
    db.refresh(org)
    assert org.account.github_id == org_github_id
    renamed = f"renamed{suffix}/proj"
    r = login_from(f"member{suffix}", renamed, "push", owner_id=org_github_id)
    assert get_project_ids(r) is None
    for event_name in ("push", "issue_comment"):
        r = login_from(f"member{suffix}", repository, event_name, owner_id=999)
        assert r.status_code == 403, event_name
    # Nor is one made after the org was added here
    org.account.github_id = None
    db.add(org.account)
    db.commit()
    org_created_at = "2100-01-01T00:00:00Z"
    r = login_from(f"member{suffix}", repository, "push")
    assert r.status_code == 403
    # Someone else's account with the same username isn't theirs
    r = login_from(f"member{suffix}", repository, "push", actor_id=1)
    assert r.status_code == 404
    db.refresh(member)
    assert member.account.github_name == f"moved{suffix}"

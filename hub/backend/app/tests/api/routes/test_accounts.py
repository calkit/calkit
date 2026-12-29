"""Tests for ``app.api.routes.accounts``."""

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.tests import authentication_token_from_email, create_random_user


def test_get_accounts(client: TestClient, db: Session) -> None:
    user = create_random_user(db)
    other = create_random_user(db)
    headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )
    # Suggested by the start of a username, to someone signed in
    start = other.account.name[:6]
    resp = client.get(f"/accounts?search={start.upper()}", headers=headers)
    assert resp.status_code == 200, resp.text
    assert other.account.name in [a["name"] for a in resp.json()]
    assert all(a["name"].startswith(start) for a in resp.json())
    assert all(a["kind"] == "user" for a in resp.json())
    resp = client.get(
        f"/accounts?search={other.account.name[2:8]}", headers=headers
    )
    assert other.account.name not in [a["name"] for a in resp.json()]
    # A wildcard is only itself, and one character says too little
    resp = client.get("/accounts?search=%25%25", headers=headers)
    assert resp.json() == []
    assert client.get("/accounts?search=a", headers=headers).status_code == 422
    assert client.get(f"/accounts?search={start}").status_code == 401

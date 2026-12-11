import base64
import hashlib
import uuid
from datetime import timedelta
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from fastapi import HTTPException
from fastapi.testclient import TestClient
from httpx import Response
from sqlmodel import Session

from app import security, users
from app.config import settings
from app.models import UserCreate
from app.tests import authentication_token_from_email


def _pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(uuid.uuid4().bytes * 2).decode()
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    return verifier, challenge


def test_oauth_flow(client: TestClient, db: Session) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"mcp-{suffix}@example.com",
            password="testpassword123",
            account_name=f"mcp{suffix}",
        ),
    )
    headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )
    # Metadata, at the paths MCP clients look
    resp = client.get("/.well-known/oauth-protected-resource/mcp")
    assert resp.status_code == 200
    assert resp.json()["resource"].endswith("/mcp")
    issuer = resp.json()["authorization_servers"][0]
    resp = client.get("/.well-known/oauth-authorization-server")
    assert resp.json()["issuer"] == issuer
    assert resp.json()["code_challenge_methods_supported"] == ["S256"]
    # Registering
    resp = client.post(
        "/oauth/register",
        json={"redirect_uris": ["http://evil.example.com/cb"]},
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_redirect_uri"
    redirect_uri = "http://localhost:3333/callback"
    resp = client.post(
        "/oauth/register",
        json={"redirect_uris": [redirect_uri], "client_name": "Claude Code"},
    )
    assert resp.status_code == 201, resp.text
    client_id = resp.json()["client_id"]
    assert resp.json()["token_endpoint_auth_method"] == "none"
    # A client ID is not a login
    resp = client.post(
        "/login/test-token",
        headers={"Authorization": f"Bearer {client_id}"},
    )
    assert resp.status_code == 403
    # Authorizing
    verifier, challenge = _pkce()
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "xyz",
    }
    resp = client.get(
        "/oauth/authorize",
        params=params | {"client_id": "nope"},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    resp = client.get(
        "/oauth/authorize",
        params=params | {"redirect_uri": "http://localhost:4444/cb"},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    resp = client.get(
        "/oauth/authorize",
        params=params | {"code_challenge_method": "plain"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["location"].startswith(redirect_uri)
    assert "error=invalid_request" in resp.headers["location"]
    resp = client.get(
        "/oauth/authorize", params=params, follow_redirects=False
    )
    assert resp.status_code == 302
    location = urlparse(resp.headers["location"])
    assert resp.headers["location"].startswith(
        f"{settings.frontend_host}/oauth/authorize?"
    )
    query = {k: v[0] for k, v in parse_qs(location.query).items()}
    assert query["client_name"] == "Claude Code"
    assert query["state"] == "xyz"
    # Approving takes a person signed in, and can be declined
    approval = {
        k: query[k]
        for k in [
            "client_id",
            "redirect_uri",
            "code_challenge",
            "code_challenge_method",
            "state",
        ]
    }
    resp = client.post("/oauth/approve", json=approval)
    assert resp.status_code == 401
    resp = client.post(
        "/oauth/approve",
        headers=headers,
        json=approval | {"approve": False},
    )
    assert resp.status_code == 200, resp.text
    assert "error=access_denied" in resp.json()["redirect_url"]
    resp = client.post("/oauth/approve", headers=headers, json=approval)
    assert resp.status_code == 200, resp.text
    back = urlparse(resp.json()["redirect_url"])
    assert f"http://{back.netloc}{back.path}" == redirect_uri
    back_query = {k: v[0] for k, v in parse_qs(back.query).items()}
    assert back_query["state"] == "xyz"
    code = back_query["code"]
    # Trading the code
    token_req = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": verifier,
    }
    resp = client.post(
        "/oauth/token", data=token_req | {"code_verifier": "wrong"}
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_grant"
    resp = client.post(
        "/oauth/token",
        data=token_req | {"redirect_uri": "http://localhost:4444/cb"},
    )
    assert resp.json()["error"] == "invalid_grant"
    resp = client.post("/oauth/token", data=token_req)
    assert resp.status_code == 200, resp.text
    tokens = resp.json()
    assert tokens["token_type"] == "Bearer"
    assert tokens["refresh_token"]
    # Once only
    resp = client.post("/oauth/token", data=token_req)
    assert resp.json()["error"] == "invalid_grant"
    # The token works at the MCP server, and nowhere else in the API
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    mcp_headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    resp = client.post("/mcp", headers=mcp_headers, json=ping)
    assert resp.status_code == 200, resp.text
    assert resp.json()["result"] == {}
    resp = client.post("/login/test-token", headers=mcp_headers)
    assert resp.status_code == 403
    assert client.get("/user/projects", headers=mcp_headers).status_code == 403
    resp = client.post("/oauth/approve", headers=mcp_headers, json=approval)
    assert resp.status_code == 403
    resp = client.post("/login/test-token", headers=headers)
    assert resp.json()["account_name"] == f"mcp{suffix}"
    # Refreshing
    resp = client.post(
        "/oauth/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
        },
    )
    assert resp.status_code == 200, resp.text
    # Still only for the MCP server, however it's refreshed
    refreshed = resp.json()
    for route, data in [
        ("/oauth/token", {"grant_type": "refresh_token"}),
        ("/login/refresh", None),
    ]:
        mcp_headers = {"Authorization": f"Bearer {refreshed['access_token']}"}
        resp = client.post("/mcp", headers=mcp_headers, json=ping)
        assert resp.status_code == 200, resp.text
        resp = client.post("/login/test-token", headers=mcp_headers)
        assert resp.status_code == 403
        body = {"refresh_token": refreshed["refresh_token"]}
        resp = (
            client.post(route, data=data | body)
            if data is not None
            else client.post(route, json=body)
        )
        assert resp.status_code == 200, resp.text
        refreshed = resp.json()
    mcp_headers = {"Authorization": f"Bearer {refreshed['access_token']}"}
    assert (
        client.post("/mcp", headers=mcp_headers, json=ping).status_code == 200
    )
    resp = client.post("/login/test-token", headers=mcp_headers)
    assert resp.status_code == 403
    resp = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "refresh_token": "nope"},
    )
    assert resp.json()["error"] == "invalid_grant"
    resp = client.post("/oauth/token", data={"grant_type": "password"})
    assert resp.json()["error"] == "unsupported_grant_type"


def test_mcp(client: TestClient, db: Session) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"mcptools-{suffix}@example.com",
            password="testpassword123",
            account_name=f"mcptools{suffix}",
        ),
    )
    headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )

    def rpc(
        method: str,
        params: dict[str, Any] | None = None,
        msg_id: int | None = 1,
    ) -> Response:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if msg_id is not None:
            msg["id"] = msg_id
        return client.post("/mcp", headers=headers, json=msg)

    # Not signed in: where to sign in is in the challenge
    resp = client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}
    )
    assert resp.status_code == 401
    assert "oauth-protected-resource/mcp" in (resp.headers["www-authenticate"])
    resp = client.post(
        "/mcp",
        headers={"Authorization": "Bearer bad"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert resp.status_code == 401
    # Nor does a token a CI run got for one repo's projects work here
    repo_token = security.create_access_token(
        subject=user.id,
        expires_delta=timedelta(minutes=5),
        add_payload={"github_repo": "someone/repo", "project_ids": []},
    )
    resp = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {repo_token}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert resp.status_code == 401
    assert client.get("/mcp", headers=headers).status_code == 405
    # Lifecycle
    resp = rpc("initialize", {"protocolVersion": "2025-06-18"})
    assert resp.status_code == 200
    result = resp.json()["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["serverInfo"]["name"] == "calkit"
    assert "tools" in result["capabilities"]
    resp = rpc("initialize", {"protocolVersion": "1999-01-01"})
    assert resp.json()["result"]["protocolVersion"] == "2025-06-18"
    resp = rpc("notifications/initialized", msg_id=None)
    assert resp.status_code == 202
    assert rpc("ping").json()["result"] == {}
    resp = rpc("nope")
    assert resp.json()["error"]["code"] == -32601
    # Tools
    tools = {t["name"]: t for t in rpc("tools/list").json()["result"]["tools"]}
    assert {
        "list_projects",
        "get_project",
        "list_files",
        "read_file",
        "write_file",
        "create_project",
        "sync_overleaf",
    } == set(tools)
    assert all("inputSchema" in t for t in tools.values())
    # What Claude's connector directory asks of every tool
    for tool in tools.values():
        assert tool["title"]
        hints = tool["annotations"]
        assert "readOnlyHint" in hints or "destructiveHint" in hints
    assert tools["read_file"]["annotations"]["readOnlyHint"] is True
    assert tools["write_file"]["annotations"]["destructiveHint"] is True
    resp = rpc("tools/call", {"name": "list_projects", "arguments": {}})
    result = resp.json()["result"]
    assert result["isError"] is False
    assert result["structuredContent"] == {"count": 0, "projects": []}
    # Failures are tool errors the agent can read
    resp = rpc(
        "tools/call",
        {
            "name": "get_project",
            "arguments": {"owner": "nobody-here", "name": "nothing"},
        },
    )
    result = resp.json()["result"]
    assert result["isError"] is True
    assert "404" in result["content"][0]["text"]
    resp = rpc(
        "tools/call", {"name": "get_project", "arguments": {"owner": "x"}}
    )
    assert resp.json()["result"]["isError"] is True
    assert "name is required" in resp.json()["result"]["content"][0]["text"]
    resp = rpc(
        "tools/call",
        {
            "name": "get_project",
            "arguments": {"owner": 1, "name": "x", "nope": "y"},
        },
    )
    text = resp.json()["result"]["content"][0]["text"]
    assert "owner must be a string" in text
    assert "nope isn't an argument" in text
    # So is a tool that breaks, without saying how
    with patch(
        "app.api.routes.mcp.projects_core.get_owned_projects",
        side_effect=RuntimeError("secret detail"),
    ):
        resp = rpc("tools/call", {"name": "list_projects", "arguments": {}})
    assert resp.status_code == 200
    result = resp.json()["result"]
    assert result["isError"] is True
    assert "secret detail" not in result["content"][0]["text"]
    resp = rpc("tools/call", {"name": "nope", "arguments": {}})
    assert resp.json()["error"]["code"] == -32602
    # Overleaf syncs go through the web app's route, conflicts included
    from app.api.routes.projects.core import OverleafSyncResponse

    with patch(
        "app.api.routes.mcp.projects_core.post_project_overleaf_sync",
        return_value=OverleafSyncResponse(
            commits_from_overleaf=2,
            overleaf_commit="abc",
            project_commit="def",
            committed_overleaf=True,
            committed_project=True,
        ),
    ) as sync:
        resp = rpc(
            "tools/call",
            {
                "name": "sync_overleaf",
                "arguments": {"owner": "me", "name": "p", "path": "paper"},
            },
        )
        assert sync.call_args.kwargs["req"].path == "paper"
        assert sync.call_args.kwargs["owner_name"] == "me"
        result = resp.json()["result"]
        assert result["isError"] is False
        assert result["structuredContent"]["commits_from_overleaf"] == 2
        sync.side_effect = HTTPException(409, "Changed on Overleaf")
        resp = rpc(
            "tools/call",
            {
                "name": "sync_overleaf",
                "arguments": {"owner": "me", "name": "p", "path": "paper"},
            },
        )
        result = resp.json()["result"]
        assert result["isError"] is True
        assert "409: Changed on Overleaf" in result["content"][0]["text"]
    # Batches
    resp = client.post(
        "/mcp",
        headers=headers,
        json=[
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ],
    )
    assert resp.json() == [{"jsonrpc": "2.0", "id": 1, "result": {}}]

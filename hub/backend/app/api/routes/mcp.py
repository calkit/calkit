"""An MCP server for the hub, so agents like Claude can work with a user's
projects, and the OAuth endpoints MCP clients use to sign in to it.

The server speaks MCP's Streamable HTTP transport statelessly: each POST to
``/mcp`` is one JSON-RPC message, or a batch, answered with JSON, so there
are no sessions to keep and nothing to stream.

Signing in follows the MCP authorization spec: the client finds this hub's
OAuth metadata, registers itself, and sends the user to ``/oauth/authorize``,
which hands off to a page in the web app where they approve it. Client
registrations and authorization codes are signed rather than stored, so no
table is needed for either, and tokens are the same access and refresh pair
the CLI's device login gets, ended like those by signing out of other
sessions.
"""

import base64
import binascii
import hashlib
import io
import json
import logging
import secrets
import uuid
from datetime import timedelta
from typing import Annotated, Any, Callable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import jwt
import yaml
from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response
from jwt.exceptions import InvalidTokenError
from pydantic import BaseModel
from sqlmodel import Session

import calkit.config
import calkit.hub
from app import cache, security
from app.api.deps import SessionDep, SessionUser, get_current_user
from app.api.routes import login
from app.api.routes.projects import core as projects_core
from app.config import settings
from app.core import utcnow
from app.models import ProjectPost, RefreshTokenRequest, Token, User
from app.version import get_version

logger = logging.getLogger(__name__)

router = APIRouter()

MCP_PROTOCOL_VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"]
OAUTH_CODE_TTL_SECONDS = 300
OAUTH_CLIENT_PURPOSE = "oauth-client"
OAUTH_CODE_PURPOSE = "oauth-code"


def get_api_url() -> str:
    """This hub's API URL, as clients reach it, e.g.,
    https://api.calkit.io.
    """
    return calkit.hub.get_api_url(
        calkit.config.normalize_hub_url(settings.frontend_host)
    ).rstrip("/")


def get_resource_metadata_url() -> str:
    return f"{get_api_url()}/.well-known/oauth-protected-resource/mcp"


def _protected_resource_metadata() -> dict[str, Any]:
    return {
        "resource": f"{get_api_url()}/mcp",
        "authorization_servers": [get_api_url()],
        "bearer_methods_supported": ["header"],
        "resource_name": "Calkit",
        "resource_documentation": "https://docs.calkit.org",
    }


@router.get(
    "/.well-known/oauth-protected-resource/mcp", include_in_schema=False
)
@router.get("/.well-known/oauth-protected-resource", include_in_schema=False)
def get_oauth_protected_resource() -> dict[str, Any]:
    """What MCP clients read to find where to sign in for ``/mcp``."""
    return _protected_resource_metadata()


@router.get("/.well-known/oauth-authorization-server", include_in_schema=False)
@router.get(
    "/.well-known/oauth-authorization-server/mcp", include_in_schema=False
)
def get_oauth_authorization_server() -> dict[str, Any]:
    api_url = get_api_url()
    return {
        "issuer": api_url,
        "authorization_endpoint": f"{api_url}/oauth/authorize",
        "token_endpoint": f"{api_url}/oauth/token",
        "registration_endpoint": f"{api_url}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": ["projects"],
    }


def _oauth_error(
    error: str, description: str, status_code: int = 400
) -> JSONResponse:
    return JSONResponse(
        {"error": error, "error_description": description},
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


def _valid_redirect_uri(uri: Any) -> bool:
    """Whether a client may be sent back to ``uri``: anything over HTTPS,
    or plain HTTP only to this machine, which is where a local client like
    Claude Code listens.
    """
    if not isinstance(uri, str) or len(uri) > 2000:
        return False
    parsed = urlparse(uri)
    if parsed.fragment or not parsed.netloc:
        return False
    if parsed.scheme == "https":
        return True
    return parsed.scheme == "http" and parsed.hostname in (
        "localhost",
        "127.0.0.1",
        "::1",
    )


class OAuthClient(BaseModel):
    client_id: str
    client_name: str
    redirect_uris: list[str]


def _read_client(client_id: str) -> OAuthClient | None:
    """The registration a client ID carries, if this hub signed it."""
    try:
        payload = jwt.decode(
            client_id, settings.SECRET_KEY, algorithms=[security.ALGORITHM]
        )
    except InvalidTokenError:
        return None
    if payload.get("purpose") != OAUTH_CLIENT_PURPOSE:
        return None
    return OAuthClient(
        client_id=client_id,
        client_name=str(payload.get("client_name") or "An MCP client"),
        redirect_uris=list(payload.get("redirect_uris") or []),
    )


@router.post("/oauth/register", include_in_schema=False)
async def post_oauth_register(request: Request) -> JSONResponse:
    """Register an MCP client (RFC 7591).

    Clients are public, with no secret, and the client ID is the signed
    registration itself, so nothing is stored and a client can't claim
    redirect URIs it didn't register.
    """
    try:
        body = await request.json()
    except Exception:
        return _oauth_error("invalid_client_metadata", "Body must be JSON")
    if not isinstance(body, dict):
        return _oauth_error("invalid_client_metadata", "Body must be JSON")
    redirect_uris = body.get("redirect_uris")
    if (
        not isinstance(redirect_uris, list)
        or not redirect_uris
        or len(redirect_uris) > 10
        or not all(_valid_redirect_uri(u) for u in redirect_uris)
    ):
        return _oauth_error(
            "invalid_redirect_uri",
            "Redirect URIs must use HTTPS, or HTTP to localhost",
        )
    client_name = str(body.get("client_name") or "An MCP client")[:100]
    issued_at = int(utcnow().timestamp())
    client_id = jwt.encode(
        {
            "purpose": OAUTH_CLIENT_PURPOSE,
            "client_name": client_name,
            "redirect_uris": redirect_uris,
            "iat": issued_at,
        },
        settings.SECRET_KEY,
        algorithm=security.ALGORITHM,
    )
    return JSONResponse(
        {
            "client_id": client_id,
            "client_id_issued_at": issued_at,
            "client_name": client_name,
            "redirect_uris": redirect_uris,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
        status_code=201,
    )


def _with_query(uri: str, params: dict[str, str | None]) -> str:
    parsed = urlparse(uri)
    query = parse_qsl(parsed.query) + [
        (k, v) for k, v in params.items() if v is not None
    ]
    return urlunparse(parsed._replace(query=urlencode(query)))


@router.get("/oauth/authorize", include_in_schema=False)
def get_oauth_authorize(
    client_id: str,
    redirect_uri: str,
    response_type: str = "code",
    code_challenge: str | None = None,
    code_challenge_method: str | None = None,
    state: str | None = None,
    scope: str | None = None,
    resource: str | None = None,
) -> Response:
    """Send the user to the web app to approve a client.

    A bad client or redirect URI is refused here rather than redirected, so
    this can't be used to bounce someone to an arbitrary site.
    """
    client = _read_client(client_id)
    if client is None:
        raise HTTPException(400, "Unknown client")
    if redirect_uri not in client.redirect_uris:
        raise HTTPException(400, "Redirect URI isn't registered")
    if response_type != "code":
        return RedirectResponse(
            _with_query(
                redirect_uri,
                {"error": "unsupported_response_type", "state": state},
            ),
            status_code=302,
        )
    if not code_challenge or code_challenge_method != "S256":
        return RedirectResponse(
            _with_query(
                redirect_uri,
                {
                    "error": "invalid_request",
                    "error_description": "PKCE with S256 is required",
                    "state": state,
                },
            ),
            status_code=302,
        )
    params = {
        "client_id": client_id,
        "client_name": client.client_name,
        "redirect_uri": redirect_uri,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "state": state,
        "scope": scope,
        "resource": resource,
    }
    return RedirectResponse(
        _with_query(f"{settings.frontend_host}/oauth/authorize", params),
        status_code=302,
    )


class OAuthApproval(BaseModel):
    client_id: str
    redirect_uri: str
    code_challenge: str
    code_challenge_method: str = "S256"
    state: str | None = None
    scope: str | None = None
    resource: str | None = None
    approve: bool = True


class OAuthApprovalResponse(BaseModel):
    redirect_url: str
    client_name: str


@router.post("/oauth/approve")
def post_oauth_approve(
    session: SessionDep,
    current_user: SessionUser,
    req: OAuthApproval,
) -> OAuthApprovalResponse:
    """Approve, or deny, an MCP client's access to the signed-in user's
    account, giving the URL to send the browser back to.

    Only a person signed in to the web app can approve, not a token, since
    a token could otherwise be traded for another.
    """
    client = _read_client(req.client_id)
    if client is None:
        raise HTTPException(400, "Unknown client")
    if req.redirect_uri not in client.redirect_uris:
        raise HTTPException(400, "Redirect URI isn't registered")
    if not req.approve:
        return OAuthApprovalResponse(
            redirect_url=_with_query(
                req.redirect_uri,
                {"error": "access_denied", "state": req.state},
            ),
            client_name=client.client_name,
        )
    if req.code_challenge_method != "S256" or not req.code_challenge:
        raise HTTPException(400, "PKCE with S256 is required")
    code = jwt.encode(
        {
            "purpose": OAUTH_CODE_PURPOSE,
            "sub": str(current_user.id),
            "cid": hashlib.sha256(req.client_id.encode()).hexdigest(),
            "client_name": client.client_name,
            "redirect_uri": req.redirect_uri,
            "code_challenge": req.code_challenge,
            "jti": secrets.token_urlsafe(16),
            "exp": utcnow() + timedelta(seconds=OAUTH_CODE_TTL_SECONDS),
        },
        settings.SECRET_KEY,
        algorithm=security.ALGORITHM,
    )
    logger.info(
        f"User {current_user.email} approved MCP client {client.client_name!r}"
    )
    return OAuthApprovalResponse(
        redirect_url=_with_query(
            req.redirect_uri,
            {"code": code, "state": req.state, "iss": get_api_url()},
        ),
        client_name=client.client_name,
    )


def _token_response(token: Any) -> JSONResponse:
    return JSONResponse(
        {
            "access_token": token.access_token,
            "token_type": "Bearer",
            "expires_in": token.expires_in,
            "refresh_token": token.refresh_token,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.post("/oauth/token", include_in_schema=False)
def post_oauth_token(
    session: SessionDep,
    grant_type: Annotated[str, Form()],
    code: Annotated[str | None, Form()] = None,
    redirect_uri: Annotated[str | None, Form()] = None,
    client_id: Annotated[str | None, Form()] = None,
    code_verifier: Annotated[str | None, Form()] = None,
    refresh_token: Annotated[str | None, Form()] = None,
) -> JSONResponse:
    """Trade an authorization code, or a refresh token, for tokens."""
    if grant_type == "refresh_token":
        if not refresh_token:
            return _oauth_error("invalid_request", "refresh_token is missing")
        try:
            token = login.refresh_access_token(
                session=session,
                body=RefreshTokenRequest(refresh_token=refresh_token),
            )
        except HTTPException as e:
            return _oauth_error("invalid_grant", str(e.detail))
        return _token_response(token)
    if grant_type != "authorization_code":
        return _oauth_error(
            "unsupported_grant_type", f"{grant_type} isn't supported"
        )
    if not code or not redirect_uri or not client_id or not code_verifier:
        return _oauth_error(
            "invalid_request",
            "code, redirect_uri, client_id, and code_verifier are required",
        )
    try:
        payload = jwt.decode(
            code, settings.SECRET_KEY, algorithms=[security.ALGORITHM]
        )
    except InvalidTokenError:
        return _oauth_error("invalid_grant", "Invalid or expired code")
    challenge = (
        base64.urlsafe_b64encode(
            hashlib.sha256(code_verifier.encode()).digest()
        )
        .decode()
        .rstrip("=")
    )
    if (
        payload.get("purpose") != OAUTH_CODE_PURPOSE
        or payload.get("cid") != hashlib.sha256(client_id.encode()).hexdigest()
        or payload.get("redirect_uri") != redirect_uri
        or not secrets.compare_digest(
            str(payload.get("code_challenge")), challenge
        )
    ):
        return _oauth_error("invalid_grant", "Invalid code")
    # Codes are signed, not stored, so the cache is what makes each one
    # good for a single use
    if not cache.claim(
        cache.make_key("oauth-code", str(payload.get("jti"))),
        ttl=OAUTH_CODE_TTL_SECONDS * 2,
    ):
        return _oauth_error("invalid_grant", "Code has already been used")
    user = session.get(User, uuid.UUID(payload["sub"]))
    if user is None or not user.is_active:
        return _oauth_error("invalid_grant", "User is not active")
    access_token, raw_refresh, refresh_db = login._make_tokens(
        user.id, description=f"{payload.get('client_name')} (MCP)"
    )
    session.add(refresh_db)
    session.commit()
    logger.info(f"Issued MCP tokens to {user.email}")
    return _token_response(
        Token(
            access_token=access_token,
            expires_in=login.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            refresh_token=raw_refresh,
        )
    )


class ToolError(Exception):
    """A tool failed in a way to report to the agent, not as a server
    error.
    """


def _project_summary(project: Any) -> dict[str, Any]:
    owner = project.owner_account_name
    return {
        "owner": owner,
        "name": project.name,
        "title": project.title,
        "description": project.description,
        "is_public": project.is_public,
        "git_repo_url": project.git_repo_url,
        "current_user_access": getattr(project, "current_user_access", None),
        "url": f"{settings.frontend_host}/{owner}/{project.name}",
    }


def _tool_list_projects(
    session: Session, user: User, search: str | None = None, limit: int = 50
) -> dict[str, Any]:
    projects = projects_core.get_owned_projects(
        session=session,
        current_user=user,
        limit=max(1, min(int(limit), 100)),
        offset=0,
        search_for=search or None,
    )
    return {
        "count": projects.count,
        "projects": [_project_summary(p) for p in projects.data],
    }


def _tool_get_project(
    session: Session, user: User, owner: str, name: str
) -> dict[str, Any]:
    project = projects_core.get_project(
        owner_name=owner,
        project_name=name,
        session=session,
        current_user=user,
        get_extended_info=True,
    )
    return project.model_dump(mode="json", exclude_none=True)


def _tool_list_files(
    session: Session,
    user: User,
    owner: str,
    name: str,
    path: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    item = projects_core.get_project_contents(
        owner_name=owner,
        project_name=name,
        session=session,
        current_user=user,
        path=path or None,
        ref=ref or None,
    )
    if item.dir_items is None:
        raise ToolError(f"{item.path} is a file; use read_file for it")
    return {
        "path": item.path,
        "commit_sha": item.commit_sha,
        "items": [
            {
                k: v
                for k, v in {
                    "name": i.name,
                    "path": i.path,
                    "type": i.type,
                    "size": i.size,
                    "storage": i.storage,
                    "stage": i.stage,
                }.items()
                if v is not None
            }
            for i in item.dir_items
        ],
    }


MAX_READ_CHARS = 200_000


def _tool_read_file(
    session: Session,
    user: User,
    owner: str,
    name: str,
    path: str,
    ref: str | None = None,
) -> dict[str, Any]:
    item = projects_core.get_project_contents(
        owner_name=owner,
        project_name=name,
        session=session,
        current_user=user,
        path=path,
        ref=ref or None,
    )
    if item.dir_items is not None:
        raise ToolError(f"{path} is a directory; use list_files for it")
    result: dict[str, Any] = {
        "path": item.path,
        "size": item.size,
        "storage": item.storage,
        "commit_sha": item.commit_sha,
    }
    if item.content is None:
        result["note"] = "The hub didn't return this file's content"
        if item.url:
            result["url"] = item.url
        return {k: v for k, v in result.items() if v is not None}
    try:
        text = base64.b64decode(item.content).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        result["note"] = "Binary file; content isn't shown"
        if item.url:
            result["url"] = item.url
        return {k: v for k, v in result.items() if v is not None}
    result["truncated"] = len(text) > MAX_READ_CHARS
    result["content"] = text[:MAX_READ_CHARS]
    return {k: v for k, v in result.items() if v is not None}


def _tool_write_file(
    session: Session,
    user: User,
    owner: str,
    name: str,
    path: str,
    content: str,
    message: str | None = None,
) -> dict[str, Any]:
    data = content.encode("utf-8")
    if len(data) >= 1_000_000:
        raise ToolError("Files written this way must be under 1 MB")
    item = projects_core.put_project_contents(
        owner_name=owner,
        project_name=name,
        path=path,
        file=UploadFile(file=io.BytesIO(data), filename=path),
        session=session,
        current_user=user,
        message=message or f"Update {path} from MCP",
    )
    return {"path": item.path, "size": item.size, "committed": True}


def _tool_sync_overleaf(
    session: Session, user: User, owner: str, name: str, path: str
) -> dict[str, Any]:
    res = projects_core.post_project_overleaf_sync(
        owner_name=owner,
        project_name=name,
        req=projects_core.OverleafSyncPost(path=path),
        current_user=user,
        session=session,
    )
    return res.model_dump(mode="json")


def _tool_create_project(
    session: Session,
    user: User,
    name: str,
    title: str,
    description: str | None = None,
    is_public: bool = False,
) -> dict[str, Any]:
    project = projects_core.post_project(
        session=session,
        current_user=user,
        project_in=ProjectPost(
            name=name,
            title=title,
            description=description,
            is_public=bool(is_public),
            template=None,
            git_repo_exists=False,
        ),
    )
    return _project_summary(project)


def _tool_create_project_from_kit(
    session: Session,
    user: User,
    kit_base64: str,
    filename: str,
    name: str | None = None,
    title: str | None = None,
    description: str | None = None,
    is_public: bool = False,
) -> dict[str, Any]:
    try:
        kit_bytes = base64.b64decode(kit_base64, validate=True)
    except (binascii.Error, ValueError):
        raise ToolError("kit_base64 isn't valid base64")
    project = projects_core.create_project_from_kit(
        session=session,
        current_user=user,
        kit_bytes=kit_bytes,
        filename=filename,
        name=name or None,
        title=title or None,
        description=description,
        is_public=bool(is_public),
    )
    summary = _project_summary(project)
    try:
        ck_text = _tool_read_file(
            session,
            user,
            owner=project.owner_account_name,
            name=project.name,
            path="calkit.yaml",
        ).get("content")
        ck_info = yaml.safe_load(ck_text or "") or {}
    except Exception:
        ck_info = {}
    if isinstance(ck_info, dict) and ck_info.get("derived_from"):
        summary["derived_from"] = ck_info["derived_from"]
    return summary


OWNER_NAME_PROPS = {
    "owner": {
        "type": "string",
        "description": "Account name of the project's owner.",
    },
    "name": {"type": "string", "description": "The project's name."},
}
NEW_PROJECT_PROPS = {
    "description": {"type": "string"},
    "is_public": {
        "type": "boolean",
        "description": "Whether anyone can see it. Defaults to false.",
        "default": False,
    },
}

TOOLS: dict[str, tuple[dict[str, Any], Callable[..., dict[str, Any]]]] = {
    "list_projects": (
        {
            "title": "List projects",
            "annotations": {"readOnlyHint": True},
            "description": (
                "List Calkit projects the signed-in user owns or can work "
                "on, optionally filtered by a search string."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "search": {"type": "string"},
                    "limit": {"type": "integer", "default": 50},
                },
            },
        },
        _tool_list_projects,
    ),
    "get_project": (
        {
            "title": "Get project",
            "annotations": {"readOnlyHint": True},
            "description": (
                "Get a project's details and README. Read its calkit.yaml "
                "with read_file for its pipeline, figures, datasets, and "
                "derived_from."
            ),
            "inputSchema": {
                "type": "object",
                "properties": OWNER_NAME_PROPS,
                "required": ["owner", "name"],
            },
        },
        _tool_get_project,
    ),
    "list_files": (
        {
            "title": "List files",
            "annotations": {"readOnlyHint": True},
            "description": (
                "List a directory in a project, at the default branch or a "
                "given ref. Paths are relative to the project root."
            ),
            "inputSchema": {
                "type": "object",
                "properties": OWNER_NAME_PROPS
                | {"path": {"type": "string"}, "ref": {"type": "string"}},
                "required": ["owner", "name"],
            },
        },
        _tool_list_files,
    ),
    "read_file": (
        {
            "title": "Read file",
            "annotations": {"readOnlyHint": True},
            "description": "Read a text file in a project.",
            "inputSchema": {
                "type": "object",
                "properties": OWNER_NAME_PROPS
                | {"path": {"type": "string"}, "ref": {"type": "string"}},
                "required": ["owner", "name", "path"],
            },
        },
        _tool_read_file,
    ),
    "write_file": (
        {
            "title": "Write file",
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": True,
                "idempotentHint": True,
            },
            "description": (
                "Write a text file in a project and commit it to the "
                "default branch. Use for code, config, and docs, not data, "
                "which belongs in DVC. For a file in a folder linked to "
                "Overleaf, call sync_overleaf before reading it and after "
                "writing it, so edits on both sides are kept."
            ),
            "inputSchema": {
                "type": "object",
                "properties": OWNER_NAME_PROPS
                | {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "message": {
                        "type": "string",
                        "description": "Commit message.",
                    },
                },
                "required": ["owner", "name", "path", "content"],
            },
        },
        _tool_write_file,
    ),
    "sync_overleaf": (
        {
            "title": "Sync with Overleaf",
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": False,
                "openWorldHint": True,
            },
            "description": (
                "Sync a folder of a project that's linked to an Overleaf "
                "project, both ways: commits made on Overleaf come into the "
                "project, and the project's changes to that folder go to "
                "Overleaf. Linked folders are the keys of "
                ".calkit/overleaf-sync.json, or, in older projects, the "
                "'overleaf' entries of publications in calkit.yaml. Needs "
                "the user's Overleaf "
                "account connected on Calkit. A 409 means someone edited "
                "on Overleaf during the sync, so try again; edits that "
                "conflict make it fail, and need resolving locally with "
                "the Calkit CLI."
            ),
            "inputSchema": {
                "type": "object",
                "properties": OWNER_NAME_PROPS
                | {
                    "path": {
                        "type": "string",
                        "description": (
                            "The linked folder, or a file in it, e.g., "
                            "'paper' or 'paper/main.tex'."
                        ),
                    }
                },
                "required": ["owner", "name", "path"],
            },
        },
        _tool_sync_overleaf,
    ),
    "create_project": (
        {
            "title": "Create project",
            "annotations": {"readOnlyHint": False, "destructiveHint": False},
            "description": (
                "Create a new, empty Calkit project, with a GitHub repo, "
                "owned by the signed-in user."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": (
                            "Lowercase name with dashes, e.g., "
                            "'health-outcomes'."
                        ),
                    },
                    "title": {"type": "string"},
                }
                | NEW_PROJECT_PROPS,
                "required": ["name", "title"],
            },
        },
        _tool_create_project,
    ),
    "create_project_from_kit": (
        {
            "title": "Create project from kit",
            "annotations": {"readOnlyHint": False, "destructiveHint": False},
            "description": (
                "Create a new Calkit project from a figure, PDF, SVG, or "
                "HTML page with an embedded calkit (kit), so its pipeline, "
                "code, and data can be built on. Unless the kit came from "
                "one of the user's own projects, the new project records "
                "where it came from in calkit.yaml's derived_from."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "kit_base64": {
                        "type": "string",
                        "description": "The file's bytes, base64-encoded.",
                    },
                    "filename": {
                        "type": "string",
                        "description": "The file's name, e.g., 'fig.png'.",
                    },
                    "name": {
                        "type": "string",
                        "description": (
                            "Name for the new project. Defaults to the "
                            "source project's."
                        ),
                    },
                    "title": {"type": "string"},
                }
                | NEW_PROJECT_PROPS,
                "required": ["kit_base64", "filename"],
            },
        },
        _tool_create_project_from_kit,
    ),
}

MCP_INSTRUCTIONS = (
    "Calkit hosts reproducible research projects: a Git repo with a "
    "calkit.yaml that declares the pipeline, datasets, figures, and "
    "publications, with large files in DVC. Figures and pages can embed a "
    "calkit (kit) holding the code and data that made them; use "
    "create_project_from_kit to start a project from one. A publication "
    "can be linked to an Overleaf project; to edit one, call sync_overleaf, "
    "edit its files with write_file, then call sync_overleaf again."
)


def _rpc_result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _rpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": code, "message": message},
    }


def _call_tool(
    session: Session, user: User, params: dict[str, Any]
) -> dict[str, Any]:
    name = params.get("name")
    arguments = params.get("arguments") or {}
    if name not in TOOLS or not isinstance(arguments, dict):
        raise ValueError(f"Unknown tool: {name}")
    spec, func = TOOLS[name]
    # Checked against the tool's schema first, so the agent is told what to
    # fix, and a mistake in a tool itself isn't reported as the agent's
    schema = spec["inputSchema"]
    json_types: dict[str, type | tuple[type, ...]] = {
        "string": str,
        "integer": int,
        "boolean": bool,
    }
    problems = [
        f"{key} is required"
        for key in schema.get("required", [])
        if arguments.get(key) is None
    ]
    for key, value in arguments.items():
        prop = schema["properties"].get(key)
        if prop is None:
            problems.append(f"{key} isn't an argument of {name}")
        elif value is not None and (
            not isinstance(value, json_types[prop["type"]])
            or (prop["type"] == "integer" and isinstance(value, bool))
        ):
            problems.append(f"{key} must be a {prop['type']}")
    if problems:
        return _tool_error("Invalid arguments: " + "; ".join(problems))
    try:
        output = func(
            session,
            user,
            **{k: v for k, v in arguments.items() if v is not None},
        )
    except ToolError as e:
        return _tool_error(str(e))
    except HTTPException as e:
        session.rollback()
        return _tool_error(f"{e.status_code}: {e.detail}")
    except Exception:
        # The agent can act on a failed tool call, but not a failed request
        logger.exception(f"MCP tool {name} failed")
        session.rollback()
        return _tool_error(f"{name} failed with a server error")
    return {
        "content": [
            {"type": "text", "text": json.dumps(output, indent=2, default=str)}
        ],
        "structuredContent": output,
        "isError": False,
    }


def _tool_error(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _handle_message(
    session: Session, user: User, msg: Any
) -> dict[str, Any] | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600, "Invalid request")
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    # Notifications and responses get no answer
    if "id" not in msg or method is None:
        return None
    if not isinstance(params, dict):
        return _rpc_error(msg_id, -32602, "Invalid params")
    if method == "initialize":
        requested = params.get("protocolVersion")
        return _rpc_result(
            msg_id,
            {
                "protocolVersion": (
                    requested
                    if requested in MCP_PROTOCOL_VERSIONS
                    else MCP_PROTOCOL_VERSIONS[0]
                ),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "calkit", "version": get_version()},
                "instructions": MCP_INSTRUCTIONS,
            },
        )
    if method == "ping":
        return _rpc_result(msg_id, {})
    if method == "tools/list":
        return _rpc_result(
            msg_id,
            {"tools": [{"name": n} | spec for n, (spec, _) in TOOLS.items()]},
        )
    if method == "tools/call":
        try:
            return _rpc_result(msg_id, _call_tool(session, user, params))
        except ValueError as e:
            return _rpc_error(msg_id, -32602, str(e))
    return _rpc_error(msg_id, -32601, f"Method not found: {method}")


def _unauthorized(detail: str) -> JSONResponse:
    return JSONResponse(
        {"detail": detail},
        status_code=401,
        headers={
            "WWW-Authenticate": (
                f'Bearer resource_metadata="{get_resource_metadata_url()}"'
            )
        },
    )


def _handle_body(session: Session, token: str, body: Any) -> Response:
    try:
        user = get_current_user(session=session, token=token)
    except HTTPException as e:
        return _unauthorized(str(e.detail))
    if isinstance(body, list):
        responses = [
            r for m in body if (r := _handle_message(session, user, m))
        ]
        if not responses:
            return Response(status_code=202)
        return JSONResponse(responses)
    response = _handle_message(session, user, body)
    if response is None:
        return Response(status_code=202)
    return JSONResponse(response)


@router.post("/mcp", include_in_schema=False)
async def post_mcp(request: Request, session: SessionDep) -> Response:
    """Handle MCP JSON-RPC messages for the signed-in user."""
    auth = request.headers.get("authorization", "")
    scheme, _, token = auth.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return _unauthorized("Sign in to use Calkit's MCP server")
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(_rpc_error(None, -32700, "Parse error"))
    # Tools clone repos and talk to GitHub, so they run off the event loop
    return await run_in_threadpool(_handle_body, session, token.strip(), body)


@router.get("/mcp", include_in_schema=False)
@router.delete("/mcp", include_in_schema=False)
def get_mcp() -> Response:
    """This server doesn't stream or keep sessions."""
    return Response(status_code=405, headers={"Allow": "POST"})

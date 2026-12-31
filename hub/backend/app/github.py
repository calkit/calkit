"""GitHub related functionality."""

import os
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any

import jwt
import requests
from fastapi import HTTPException

from app.config import settings


class GitHubAppNotConfigured(Exception):
    """Raised when the GitHub App private key isn't available."""


def _load_app_signing_key() -> bytes:
    """Return the GitHub App private key (PEM) from settings.

    Raises GitHubAppNotConfigured if GH_APP_PRIVATE_KEY isn't set.
    """
    if not settings.GH_APP_PRIVATE_KEY:
        raise GitHubAppNotConfigured(
            "GitHub App private key not configured (set GH_APP_PRIVATE_KEY)"
        )
    # Env vars commonly carry the PEM with escaped newlines; restore them so
    # the key parses whether it was provided escaped or as a real multi-line.
    return settings.GH_APP_PRIVATE_KEY.replace("\\n", "\n").encode()


# A GitHub repo's URL, as a project's git_repo_url may give it: over HTTPS
# or HTTP, or SSH in either form, with or without ".git" and a trailing slash
_GITHUB_REPO_URL = re.compile(
    r"(?:https?://(?:www\.)?github\.com/|ssh://git@github\.com(?::22)?/"
    r"|git@github\.com:)"
    r"([A-Za-z0-9][A-Za-z0-9._-]*)/([A-Za-z0-9._][A-Za-z0-9._-]*?)"
    r"(?:\.git)?/?",
    re.IGNORECASE,
)


def parse_github_repo(url: str) -> str | None:
    """The "owner/repo" a GitHub URL is for, lowercased, so two forms of
    one repo's URL compare equal, or None if it isn't one.
    """
    match = _GITHUB_REPO_URL.fullmatch(url.strip())
    # Repos can start with ".", e.g., ".github", but aren't all dots
    if match is None or not match.group(2).strip("."):
        return None
    return f"{match.group(1)}/{match.group(2)}".lower()


def repo_is_public(repo: str) -> bool | None:
    """Whether anyone can read the GitHub repo *repo*, as "owner/repo", or
    None if GitHub couldn't say.

    Asked as Git asks, with no credentials, which the API's limit on
    anonymous requests doesn't apply to, and cached briefly, since it's
    asked on reads.
    """
    from app import cache

    key = cache.make_key("github-repo-public", repo.lower())
    cached = cache.get_json(key)
    if isinstance(cached, bool):
        return cached
    try:
        with requests.get(
            f"https://github.com/{repo}.git/info/refs",
            params={"service": "git-upload-pack"},
            timeout=10,
            stream=True,
        ) as resp:
            status = resp.status_code
    except requests.RequestException:
        return None
    # GitHub answers a private repo as it does a missing one, asking for
    # credentials
    if status == 200:
        public = True
    elif status in (401, 403, 404):
        public = False
    else:
        return None
    cache.set_json(key, public, ttl=600)
    return public


def create_app_token() -> str:
    client_id = os.environ["GH_CLIENT_ID"]
    signing_key = _load_app_signing_key()
    payload = {
        # Issued at time
        "iat": int(time.time()),
        # JWT expiration time (10 minutes maximum)
        "exp": int(time.time()) + 600,
        # GitHub App's client ID
        "iss": client_id,
    }
    # Create JWT
    encoded_jwt = jwt.encode(payload, signing_key, algorithm="RS256")
    return encoded_jwt


# Cache of GitHub App installation tokens, keyed by (owner, repo) -> (token,
# expiry_epoch). Installation tokens are valid ~1 hour; reusing them until just
# before expiry means a GitHub-less user's request doesn't mint a fresh token
# (two GitHub API calls) on every repo operation. This is a per-worker
# in-process cache, so each worker mints at most once per repo per ~hour.
_installation_token_cache: dict[
    tuple[str, str, bool, tuple[tuple[str, str], ...]], tuple[str, float]
] = {}
_installation_token_cache_lock = threading.Lock()
# Refresh this long before GitHub's stated expiry so a cached token can't lapse
# mid-request.
_INSTALLATION_TOKEN_SAFETY_SECONDS = 300


def get_app_installation_token(
    owner_name: str,
    repo_name: str,
    read_only: bool = False,
    permissions: dict[str, str] | None = None,
) -> str:
    """Return a GitHub App installation access token scoped to one repo.

    See ``get_app_installation_token_and_expiry``.
    """
    return get_app_installation_token_and_expiry(
        owner_name, repo_name, read_only=read_only, permissions=permissions
    )[0]


def get_app_installation_token_and_expiry(
    owner_name: str,
    repo_name: str,
    read_only: bool = False,
    permissions: dict[str, str] | None = None,
) -> tuple[str, float]:
    """Return a GitHub App installation access token scoped to one repo,
    and when to stop using it, a little before GitHub's expiry.

    Used to perform git operations on behalf of users who have native Calkit
    access to a project but no personal GitHub token (e.g. email/Google
    signups). Tokens are cached in-process and reused until shortly before they
    expire. The caller must have authorized the user's access first.

    ``read_only`` narrows the token to ``contents: read``, so it can clone
    and fetch but not push. The shared read-only checkout takes one of
    these: it is read by everyone with access to the project, and a token
    that cannot write is a better guarantee than one that merely shouldn't.
    Cached separately, so a reader never picks up a writable token.

    Otherwise it has the installation's permissions except ``workflows`` and
    ``actions``, since anyone with write access on the hub gets one, and a
    workflow it could push would run with the repo's secrets. Pass
    ``permissions`` to ask for exactly those instead, e.g., to push a
    workflow the hub wrote itself.
    """
    cache_key = (
        owner_name.lower(),
        repo_name.lower(),
        read_only,
        tuple(sorted((permissions or {}).items())),
    )
    now = time.time()
    with _installation_token_cache_lock:
        cached = _installation_token_cache.get(cache_key)
        if cached is not None and cached[1] > now:
            return cached
    # Miss or expired: mint a fresh token. Done outside the lock so requests
    # for different repos don't serialize; a rare concurrent double-mint just
    # yields two valid tokens.
    token, expires_at = _mint_app_installation_token(
        owner_name, repo_name, read_only=read_only, permissions=permissions
    )
    # ~50 min fallback if GitHub omits expires_at for some reason.
    expiry = now + 3000.0
    if expires_at:
        try:
            parsed = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            expiry = parsed.timestamp() - _INSTALLATION_TOKEN_SAFETY_SECONDS
        except ValueError:
            pass
    with _installation_token_cache_lock:
        _installation_token_cache[cache_key] = (token, expiry)
    return token, expiry


def _mint_app_installation_token(
    owner_name: str,
    repo_name: str,
    read_only: bool = False,
    permissions: dict[str, str] | None = None,
) -> tuple[str, str | None]:
    """Mint a fresh installation token, returning (token, expires_at)."""
    app_jwt = create_app_token()
    headers = {
        "Authorization": f"Bearer {app_jwt}",
        "Accept": "application/vnd.github+json",
    }
    resp = requests.get(
        f"https://api.github.com/repos/{owner_name}/{repo_name}/installation",
        headers=headers,
        timeout=15,
    )
    if resp.status_code != 200:
        # Include GitHub's status and message so real causes are visible: a
        # 401 ("could not be decoded") means GH_APP_PRIVATE_KEY doesn't match
        # the App for GH_CLIENT_ID; a 404 means the App isn't installed on the
        # repo. Reporting a bare "installation not found" hides the difference.
        raise HTTPException(
            502,
            "Could not look up the Calkit GitHub App installation for "
            f"{owner_name}/{repo_name}: GitHub returned {resp.status_code} "
            f"({resp.text[:200]})",
        )
    installation = resp.json()
    if permissions is None and read_only:
        permissions = {"contents": "read"}
    elif permissions is None:
        # Narrowing is allowed; widening is not
        permissions = {
            name: level
            for name, level in (
                installation.get("permissions") or {"contents": "write"}
            ).items()
            if name not in ("workflows", "actions")
        }
    resp = requests.post(
        f"https://api.github.com/app/installations/{installation['id']}"
        "/access_tokens",
        headers=headers,
        json={"repositories": [repo_name], "permissions": permissions},
        timeout=15,
    )
    if resp.status_code not in (200, 201):
        raise HTTPException(
            502,
            "Could not mint a Calkit GitHub App installation token for "
            f"{owner_name}/{repo_name}: GitHub returned {resp.status_code} "
            f"({resp.text[:200]})",
        )
    data = resp.json()
    return data["token"], data.get("expires_at")


def token_resp_text_to_dict(resp_text: str) -> dict:
    items = resp_text.split("&")
    out = {}
    for item in items:
        key, value = item.split("=")
        out[key] = value
    return out


def made_before(info: dict[str, Any], when: datetime | None) -> bool:
    """Whether a GitHub account or repo was made before a naive UTC time,
    give or take differences between clocks.
    """
    made = datetime.fromisoformat(info["created_at"].replace("Z", "+00:00"))
    return when is None or made.replace(tzinfo=None) <= when + timedelta(
        minutes=5
    )


def has_verified_email(access_token: str, email: str) -> bool:
    """Whether GitHub verified this email for the token's user."""
    resp = requests.get(
        "https://api.github.com/user/emails",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=10,
    )
    emails = resp.json() if resp.status_code == 200 else None
    if not isinstance(emails, list):
        return False
    return any(
        isinstance(e, dict)
        and e.get("verified") is True
        and str(e.get("email", "")).lower() == email.lower()
        for e in emails
    )


def resolve_email(access_token: str) -> tuple[str, bool]:
    """Pick the email to identify a GitHub user by, and say if it's verified.

    Returns the primary address when there is one, since that's the address
    the user thinks of as theirs, falling back to the first verified one and
    then to the first listed. The verified flag comes back with it rather
    than being enforced here: creating a brand new account from an
    unverified address is harmless, but attaching a GitHub identity to an
    account that already exists is not, and only the caller knows which of
    those it's doing.
    """
    resp = requests.get(
        "https://api.github.com/user/emails",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    emails = resp.json() if resp.status_code == 200 else None
    if not isinstance(emails, list):
        raise HTTPException(400, "Could not fetch your GitHub email addresses")
    if not emails:
        raise HTTPException(400, "Your GitHub account has no email address")
    primary = [e for e in emails if e.get("primary")]
    verified = [e for e in emails if e.get("verified")]
    chosen = (primary or verified or emails)[0]
    email = chosen.get("email")
    if not email:
        raise HTTPException(400, "Your GitHub account has no email address")
    return email, bool(chosen.get("verified"))


API_URL = "https://api.github.com"


def call_api(
    method: str, path: str, token: str, **kwargs: Any
) -> requests.Response:
    """Call GitHub's REST API, raising a 502 if it can't be reached."""
    try:
        return requests.request(
            method,
            f"{API_URL}{path}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=20,
            **kwargs,
        )
    except requests.RequestException as e:
        raise HTTPException(502, f"Couldn't reach GitHub: {e}")


def get_app_write_token(repo: str) -> str:
    """A token from Calkit's GitHub App that can write only contents and
    pull requests to a repo, e.g., for someone without a GitHub account
    sent a link, or a 409 saying why there isn't one."""
    owner, name = repo.split("/", 1)
    try:
        return get_app_installation_token(
            owner,
            name,
            permissions={"contents": "write", "pull_requests": "write"},
        )
    except GitHubAppNotConfigured:
        raise HTTPException(409, "Saving isn't set up on this hub")
    except HTTPException as e:
        if "returned 404" in str(e.detail):
            raise HTTPException(
                409, f"Calkit's GitHub App isn't installed on {repo}"
            )
        raise HTTPException(
            409, f"Calkit's GitHub App can't write pull requests to {repo}"
        )

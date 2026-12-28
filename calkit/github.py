"""Functionality for working with GitHub."""

import os
from functools import partial
from typing import Literal

import dotenv
import requests
from requests.exceptions import HTTPError

import calkit


def get_token(allow_login: bool = True) -> str:
    """Get a GitHub token from the config, the environment, or the hub.

    Unless ``allow_login``, nobody is asked to sign in to the hub for one.
    """
    dotenv.load_dotenv()
    token = calkit.config.read().github_token
    if token is None:
        token = os.getenv("GITHUB_TOKEN")
    if token is None:
        token = calkit.hub.get(
            "/user/github-token",
            allow_login=allow_login,
            max_retries=10 if allow_login else 2,
        )["access_token"]
    return token


def get_base_url() -> str:
    return os.getenv("CALKIT_GITHUB_API_URL") or "https://api.github.com"


def _request(
    kind: Literal["get", "post", "put", "patch", "delete"],
    path: str,
    params: dict | None = None,
    json: dict | None = None,
    data: dict | None = None,
    headers: dict | None = None,
    as_json=True,
    **kwargs,
):
    if headers is None:
        headers = {}
    if "Authorization" not in headers:
        headers = headers | {"Authorization": f"Bearer {get_token()}"}
    func = getattr(requests, kind)
    resp = func(
        get_base_url() + path,
        params=params,
        json=json,
        data=data,
        headers=headers,
        **kwargs,
    )
    if resp.status_code >= 400:
        resp_json = resp.json()
        msg = f"{resp.status_code}: "
        if "message" in resp_json:
            msg += resp_json["message"]
        if "errors" in resp_json:
            msg += f"\nErrors:\n{resp_json['errors']}"
        raise HTTPError(msg)
    resp.raise_for_status()
    if as_json:
        return resp.json()
    else:
        return resp


get = partial(_request, "get")
post = partial(_request, "post")
patch = partial(_request, "patch")
put = partial(_request, "put")
delete = partial(_request, "delete")


def get_release(repo_name: str, tag_name: str) -> dict | None:
    """Get the release published for a tag in ``repo_name``, i.e.,
    ``owner/repo``, or None if there isn't one, e.g., since it's still a
    draft there.
    """
    from urllib.parse import quote

    resp = requests.get(
        get_base_url()
        + f"/repos/{repo_name}/releases/tags/{quote(tag_name, safe='/')}",
        headers={"Authorization": f"Bearer {get_token()}"},
    )
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    release: dict = resp.json()
    return release


def create_release(
    repo_name: str,
    tag_name: str,
    body: str = "",
    asset_paths: dict[str, str] | None = None,
    make_latest: bool | None = None,
    title: str | None = None,
) -> dict:
    """Create a release for a tag already pushed to ``repo_name``, i.e.,
    ``owner/repo``, with each file in ``asset_paths``, keyed by the name
    it's downloaded as, and return it. It's titled with its tag unless
    ``title`` is given.

    It's a draft until every file is uploaded, and deleted if one fails or
    the upload is interrupted, so a release is never published with files
    missing. Unless ``make_latest`` is given, GitHub decides whether it's
    the repo's latest.
    """
    release = post(
        f"/repos/{repo_name}/releases",
        json=dict(
            tag_name=tag_name, name=title or tag_name, body=body, draft=True
        ),
    )
    release_path = f"/repos/{repo_name}/releases/{release['id']}"
    try:
        # Given as a URI template, e.g., ending in {?name,label}
        upload_url = release["upload_url"].split("{")[0]
        for asset_name, path in (asset_paths or {}).items():
            with open(path, "rb") as f:
                resp = requests.post(
                    upload_url,
                    params={"name": asset_name},
                    data=f,
                    headers={
                        "Authorization": f"Bearer {get_token()}",
                        "Content-Type": "application/octet-stream",
                    },
                )
            if resp.status_code >= 400:
                raise HTTPError(
                    f"Failed to upload {asset_name}: "
                    f"{resp.status_code} {resp.text[:200]}"
                )
        published: dict = patch(
            release_path,
            json=dict(draft=False)
            | (
                {}
                if make_latest is None
                else {"make_latest": "true" if make_latest else "false"}
            ),
        )
        return published
    except BaseException:
        try:
            delete(release_path, as_json=False)
        except Exception:
            pass
        raise


def can_use_ssh(interactive: bool = False) -> bool:
    """Whether Git can reach GitHub over SSH, i.e., there's a key GitHub
    accepts.

    Unless ``interactive``, nothing is asked, e.g., to trust GitHub's host
    key or for a key's passphrase, so an SSH setup that would need either
    counts as not set up.
    """
    import subprocess

    cmd = ["ssh", "-T", "-o", "ConnectTimeout=5"]
    if not interactive:
        cmd += ["-o", "BatchMode=yes"]
    try:
        p = subprocess.run(
            [*cmd, "git@github.com"],
            capture_output=True,
            text=True,
            timeout=None if interactive else 15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    # GitHub greets an accepted key, then exits with 1 since it gives no
    # shell
    return "successfully authenticated" in p.stdout + p.stderr

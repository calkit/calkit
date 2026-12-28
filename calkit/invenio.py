"""Functionality for working with InvenioRDM instances like Zenodo."""

import os
import time
from collections.abc import Callable
from functools import partial
from typing import Any, BinaryIO, Literal

import dotenv
import requests
from requests.exceptions import HTTPError

import calkit

ServiceName = Literal["zenodo", "caltechdata"]
DEFAULT_SERVICE: ServiceName = "zenodo"


# Where each service is, and its instance for testing
SITE_URLS: dict[ServiceName, dict[Literal["production", "test"], str]] = {
    "zenodo": {
        "production": "https://zenodo.org",
        "test": "https://sandbox.zenodo.org",
    },
    "caltechdata": {
        "production": "https://data.caltech.edu",
        "test": "https://data.caltechlibrary.dev",
    },
}
# What the hub asks for when connecting an account. Zenodo checks these two
# before allowing uploads, and no other InvenioRDM service has them: a token
# there can do what its user can, so the hub only asks who that is.
OAUTH_SCOPES: dict[ServiceName, str] = {
    "zenodo": "deposit:write deposit:actions",
    "caltechdata": "user:email",
}
# What the hub answers when asked for the token of an account that isn't
# connected: 401 for Zenodo, as it always has, and 409 for the rest, since
# a 401 is taken as the hub login itself having failed
NOT_CONNECTED_STATUS_CODES = (401, 409)
# How long an account being connected in a browser is waited for, and how
# often the hub is asked if it has been
ACCOUNT_CONNECT_WAIT_SECONDS = 300
ACCOUNT_CONNECT_POLL_SECONDS = 3
# When the hub last had no token to give for a service, and what it said,
# which stands for a while
HUB_REFUSAL_SECONDS = 60
_hub_refusals: dict[str, tuple[float, Exception]] = {}


def get_token_and_base_url(
    service: ServiceName = DEFAULT_SERVICE, connect: bool = False
) -> tuple[str, str]:
    """Get a token for a service and the base URL of the instance it's for.

    The token is the one in the Calkit config, else for the account connected
    to the hub, which says which instance that account is on, since its token
    only works there.

    With ``connect``, an account that isn't connected yet can be: in a
    terminal someone's at, the hub's page for it is opened in a browser and
    waited on, as logging in to the hub is.
    """
    import sys
    import webbrowser

    def get_status_code(e: HTTPError) -> int | None:
        return None if e.response is None else e.response.status_code

    def wait_for_connection(not_connected: HTTPError) -> dict:
        # The hub's token response once the account is connected
        print(f"Connect {name} by opening this URL:", flush=True)
        print(settings_url, flush=True)
        print("Waiting for connection", flush=True)
        try:
            webbrowser.open(settings_url)
        except Exception:
            pass
        deadline = time.monotonic() + ACCOUNT_CONNECT_WAIT_SECONDS
        while time.monotonic() < deadline:
            time.sleep(ACCOUNT_CONNECT_POLL_SECONDS)
            try:
                connected: dict = calkit.hub.get(path, allow_login=False)
                return connected
            except HTTPError as e:
                if get_status_code(e) not in NOT_CONNECTED_STATUS_CODES:
                    raise
        raise not_connected

    dotenv.load_dotenv()
    if service not in SITE_URLS:
        raise ValueError(f"Unknown archival service '{service}'")
    config = calkit.config.read()
    token = getattr(config, f"{service}_token")
    # The config reads CALKIT_ZENODO_TOKEN; this older name still works
    if not token and service == "zenodo":
        token = os.getenv("ZENODO_TOKEN")
    if token:
        return token, get_base_url(service)
    name = calkit.releases.SERVICES[service]["name"]
    set_token = f"set one with 'calkit config set {service}_token'"
    hub_url = calkit.hub.get_hub_url()
    settings_url = f"{hub_url}/settings?tab=connected-accounts"
    path = f"/user/{service}-token"
    can_connect = connect and calkit.hub.is_interactive_login_allowed()
    if can_connect:
        try:
            can_connect = sys.stdin.isatty() and sys.stdout.isatty()
        except Exception:
            can_connect = False
    # A command that asks for each release, e.g., to list them, only waits
    # once on a hub that has no token to give
    refusal = _hub_refusals.get(service)
    if (
        refusal is not None
        and not can_connect
        and time.monotonic() - refusal[0] < HUB_REFUSAL_SECONDS
    ):
        raise refusal[1]
    error: Exception
    try:
        try:
            resp = calkit.hub.get(path)
        except HTTPError as e:
            if (
                not can_connect
                or get_status_code(e) not in NOT_CONNECTED_STATUS_CODES
            ):
                raise
            resp = wait_for_connection(e)
    except HTTPError as e:
        status_code = get_status_code(e)
        # A hub from before it could connect the service has no such route,
        # and one without an OAuth client for it says so
        if status_code in [404, 501]:
            error = ValueError(
                f"No {name} token, and {hub_url} can't connect {name}; "
                f"{set_token}"
            )
        elif status_code in NOT_CONNECTED_STATUS_CODES:
            error = ValueError(
                f"No {name} token; connect {name} at {settings_url} or "
                f"{set_token}"
            )
        # E.g., in a hub link's session, whose token can't ask for another's
        elif status_code == 403:
            error = ValueError(
                f"No {name} token, and {hub_url} won't give one here; "
                f"{set_token}"
            )
        else:
            _hub_refusals[service] = (time.monotonic(), e)
            raise
        _hub_refusals[service] = (time.monotonic(), error)
        raise error from e
    except ValueError as e:
        # Not logged in to the hub, with nobody there to ask
        error = ValueError(
            f"No {name} token; connect {name} at {settings_url} or "
            f"{set_token} ({e})"
        )
        _hub_refusals[service] = (time.monotonic(), error)
        raise error from e
    except requests.RequestException as e:
        _hub_refusals[service] = (time.monotonic(), e)
        raise
    _hub_refusals.pop(service, None)
    base_url = resp.get("base_url")
    # An older hub doesn't say, and an override is for every request
    if not base_url or os.getenv(f"CALKIT_INVENIO_BASE_URL_{service.upper()}"):
        base_url = get_base_url(service)
    return str(resp["access_token"]), base_url


def get_token(
    service: ServiceName = DEFAULT_SERVICE, connect: bool = False
) -> str:
    return get_token_and_base_url(service, connect=connect)[0]


def get_site_url(
    service: ServiceName = DEFAULT_SERVICE, production: bool | None = None
) -> str:
    """Get the URL of a service's site: its instance for testing unless
    ``production``, which defaults to what the active hub calls for.
    """
    if service not in SITE_URLS:
        raise ValueError(f"Unknown archival service '{service}'")
    if production is None:
        production = (
            calkit.config.get_env() not in ["local", "test"]
            or os.getenv("CALKIT_USE_PROD_FOR_TESTS") == "1"
        )
    return SITE_URLS[service]["production" if production else "test"]


def get_base_url(service: ServiceName = DEFAULT_SERVICE) -> str:
    override = os.getenv(f"CALKIT_INVENIO_BASE_URL_{service.upper()}")
    if override:
        return override
    return get_site_url(service) + "/api"


# Pushing a release can mean sending hundreds of megabytes over a slow or
# distant link, so give a response plenty of time to arrive rather than
# letting requests wait forever with no timeout at all.
CONNECT_TIMEOUT = 30
READ_TIMEOUT = 600
# Gateways in front of InvenioRDM return these when they're busy, which says
# nothing about whether the request itself was valid, so it's worth sending
# again after a pause.
RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 4


def get_timeout() -> tuple[float, float]:
    """Get the connect and read timeouts to use for requests."""
    read = os.getenv("CALKIT_INVENIO_TIMEOUT")
    return CONNECT_TIMEOUT, float(read) if read else READ_TIMEOUT


def _request(
    kind: Literal["get", "post", "put", "patch", "delete"],
    path: str,
    params: dict | None = None,
    json: dict | list | None = None,
    # A dict, bytes, or a file-like object to stream
    data: Any = None,
    headers: dict | None = None,
    auth: bool = True,
    as_json: bool = True,
    service: ServiceName = DEFAULT_SERVICE,
    **kwargs,
):
    if params is None:
        params = {}
    base_url = None
    if auth and "access_token" not in params:
        token, base_url = get_token_and_base_url(service=service)
        params = params | {"access_token": token}
    if base_url is None:
        base_url = get_base_url(service=service)
    kwargs.setdefault("timeout", get_timeout())
    func = getattr(requests, kind)
    # A POST that timed out may still have been carried out on the far end,
    # e.g., leaving a draft record behind, so only repeat requests that are
    # safe to send twice
    max_attempts = 1 if kind == "post" else MAX_ATTEMPTS
    # A file being streamed as the body has to be sent from the start again
    # on each attempt, not from wherever the last one stopped reading it
    start = data.tell() if hasattr(data, "seek") else None
    for attempt in range(1, max_attempts + 1):
        if start is not None:
            data.seek(start)
        try:
            resp = func(
                base_url + path,
                params=params,
                json=json,
                data=data,
                headers=headers,
                **kwargs,
            )
        except (requests.ConnectionError, requests.Timeout):
            if attempt == max_attempts:
                raise
            time.sleep(2**attempt)
            continue
        if resp.status_code in RETRY_STATUS_CODES and attempt < max_attempts:
            time.sleep(2**attempt)
            continue
        break
    if resp.status_code >= 400:
        msg = f"{resp.status_code}: "
        try:
            resp_json = resp.json()
            if "message" in resp_json:
                msg += resp_json["message"]
            if "errors" in resp_json:
                msg += f"\nErrors:\n{resp_json['errors']}"
        except ValueError:
            msg += resp.text
        if kind == "post" and resp.status_code in RETRY_STATUS_CODES:
            # The far end may have done the work anyway, and a blind retry
            # would duplicate it, so say so rather than papering over it
            msg += (
                f"\nThis request was not retried automatically, since "
                f"{service} may have carried it out despite the error. "
                "Check for a leftover draft record before trying again."
            )
        raise HTTPError(msg, response=resp)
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

# A file sent as one request has to fit under the body size limit of every
# proxy in front of the server, e.g., Cloudflare's in front of CaltechDATA, so
# anything larger goes up in parts when the server supports it
MULTIPART_PART_SIZE = 50 * 1024 * 1024
# S3, which stores multipart uploads, accepts at most this many parts
MULTIPART_MAX_PARTS = 10_000


def get_part_size(size: int) -> int:
    """Get the part size to use for a multipart upload of ``size`` bytes."""
    min_size = -(-size // MULTIPART_MAX_PARTS)
    if min_size <= MULTIPART_PART_SIZE:
        return MULTIPART_PART_SIZE
    # Round up to a whole MiB so parts stay tidy
    mib = 1024 * 1024
    return -(-min_size // mib) * mib


class _ProgressReader:
    """Wrap a file so reading it reports how far through it has got."""

    def __init__(
        self, f: BinaryIO, size: int, progress: Callable[[int], None]
    ):
        self._f = f
        self._size = size
        self._progress = progress

    def __len__(self) -> int:
        # Lets requests send a Content-Length rather than chunking the body
        return self._size

    def read(self, n: int = -1) -> bytes:
        chunk = self._f.read(n)
        self._progress(self._f.tell())
        return chunk

    def tell(self) -> int:
        return self._f.tell()

    def seek(self, offset: int, whence: int = 0) -> int:
        pos = self._f.seek(offset, whence)
        self._progress(pos)
        return pos


def _put_part(url: str, fpath: str, offset: int, length: int) -> None:
    """Upload one part of a file to a presigned URL, retrying on failure."""
    with open(fpath, "rb") as f:
        f.seek(offset)
        chunk = f.read(length)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            resp = requests.put(url, data=chunk, timeout=get_timeout())
        except (requests.ConnectionError, requests.Timeout):
            if attempt == MAX_ATTEMPTS:
                raise
            time.sleep(2**attempt)
            continue
        if resp.status_code < 400:
            return
        if resp.status_code in RETRY_STATUS_CODES and attempt < MAX_ATTEMPTS:
            time.sleep(2**attempt)
            continue
        raise HTTPError(f"{resp.status_code}: {resp.text}")


def upload_file(
    record_id: str,
    fpath: str,
    key: str | None = None,
    service: ServiceName = DEFAULT_SERVICE,
    echo: Callable[[str], None] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> None:
    """Upload a file to a draft record and commit it.

    Files larger than one part are uploaded in parts straight to the server's
    storage when it supports multipart transfers, which keeps every request
    under the body size limits of proxies in front of the API. Otherwise the
    file is streamed from disk in a single request.

    ``progress`` is called with the bytes sent so far and the file's size.
    """
    if key is None:
        key = os.path.basename(fpath)
    if echo is None:
        echo = lambda msg: None  # noqa: E731
    size = os.path.getsize(fpath)
    if progress is None:
        report = lambda done: None  # noqa: E731
    else:
        report = lambda done: progress(done, size)  # noqa: E731
    files_path = f"/records/{record_id}/draft/files"
    entry = None
    if size > MULTIPART_PART_SIZE:
        part_size = get_part_size(size)
        n_parts = -(-size // part_size)
        try:
            resp = post(
                files_path,
                json=[
                    {
                        "key": key,
                        "size": size,
                        "transfer": {
                            "type": "M",
                            "parts": n_parts,
                            "part_size": part_size,
                        },
                    }
                ],
                service=service,
            )
            entry = next(
                (e for e in resp.get("entries", []) if e.get("key") == key),
                None,
            )
        except HTTPError as e:
            # A server without multipart support rejects the request
            # outright, leaving nothing behind, so fall back to one request
            if not str(e).startswith("4"):
                raise
            echo(f"Multipart upload not available ({e}); sending in one go")
    transfer = (entry or {}).get("transfer", {})
    if transfer.get("type") == "M":
        parts = entry.get("links", {}).get("parts")  # type: ignore[union-attr]
        if not parts:
            raise ValueError(
                f"{service} accepted a multipart upload of {key} "
                "but returned no part URLs"
            )
        part_size = transfer["part_size"]
        echo(
            f"Uploading {key} in {len(parts)} parts of "
            f"{part_size / 1e6:.0f} MB each"
        )
        done = 0
        report(done)
        for part in sorted(parts, key=lambda p: p["part"]):
            offset = (part["part"] - 1) * part_size
            length = min(part_size, size - offset)
            _put_part(part["url"], fpath, offset, length)
            done += length
            report(done)
    else:
        if entry is None:
            post(files_path, json=[{"key": key}], service=service)
        with open(fpath, "rb") as f:
            resp = put(
                f"{files_path}/{key}/content",
                headers={"Content-Type": "application/octet-stream"},
                as_json=False,
                service=service,
                data=_ProgressReader(f, size, report),
            )
    post(f"{files_path}/{key}/commit", service=service)


def extract_doi(record: dict) -> str | None:
    """Extract the DOI identifier from an InvenioRDM record or response.

    Depending on the endpoint and whether the DOI has been minted yet, the
    identifier can live in different places, so check all known locations and
    return ``None`` if it isn't present yet.
    """
    pids = record.get("pids")
    if isinstance(pids, dict):
        doi = pids.get("doi")
        if isinstance(doi, dict) and doi.get("identifier"):
            return doi["identifier"]
    if record.get("doi"):
        return record["doi"]
    metadata = record.get("metadata")
    if isinstance(metadata, dict) and metadata.get("doi"):
        return metadata["doi"]
    return None


def get_download_urls(
    record_id: int | str,
    service: ServiceName = DEFAULT_SERVICE,
    auth: bool = True,
) -> dict[str, str]:
    resp = get(f"/records/{record_id}", service=service, auth=auth)
    download_urls = [f["links"]["self"] for f in resp["files"]]
    filenames = [f["key"] for f in resp["files"]]
    urls = {}
    for fname, url in zip(filenames, download_urls):
        urls[fname] = url
    return urls


def upload_file_with_progress(
    record_id: str,
    fpath: str,
    key: str | None = None,
    service: ServiceName = DEFAULT_SERVICE,
) -> None:
    """Upload a file to a draft record, showing a progress bar."""
    from rich.progress import (
        BarColumn,
        DownloadColumn,
        Progress,
        TextColumn,
        TimeRemainingColumn,
        TransferSpeedColumn,
    )

    if key is None:
        key = os.path.basename(fpath)
    with Progress(
        TextColumn("[bold]{task.description}"),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
    ) as bar:
        task = bar.add_task(f"Uploading {key}", total=os.path.getsize(fpath))
        upload_file(
            record_id,
            fpath,
            key=key,
            service=service,
            echo=bar.console.print,
            progress=lambda done, total: bar.update(
                task, completed=done, total=total
            ),
        )

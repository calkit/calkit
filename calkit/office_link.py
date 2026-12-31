"""Calkit's side of the PowerPoint add-in: a small HTTPS server on this
machine, so the add-in, a web page in PowerPoint, can work with projects
checked out here, as the browser extension does through
``calkit.browser_link``, whose requests it answers too.

Office add-ins can't use native messaging, and a page served over HTTPS
can't reach plain HTTP, so it listens on https://localhost, on the loopback
interface only, with a certificate this machine trusts.

It answers only pages from the origins that can serve the add-in, i.e.,
calkit.io, the hub in use, the add-in's dev server, and any in
``CALKIT_OFFICE_ORIGINS``, over HTTPS, as Office requires, by the
``Origin`` header, which a web page can't forge. Anything else gets a 403
without CORS headers, so the browser keeps even that from the page, and
other sites can't drive this machine through it. Of the browser link's
requests, it answers only those the add-in sends.

Run as ``python -m calkit.office_link``, as it's started at login, which
skips the CLI, or with ``calkit office link start``.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

import calkit

DEFAULT_PORT = 43117
# How often it checks whether Calkit was upgraded under it
UPGRADE_CHECK_SECONDS = 60
# The add-in's dev server, as office-addin/scripts/manifest.mjs serves it
DEV_ORIGIN = "https://localhost:3000"
ORIGINS_ENV_VAR = "CALKIT_OFFICE_ORIGINS"
MAX_FILE_BYTES = 50 * 1024 * 1024
# Enough for a deck sent base64-encoded, to find what it shows
MAX_REQUEST_BYTES = MAX_FILE_BYTES * 4 // 3 + 1024 * 1024
# The most of a refused request's body read before refusing it
DISCARD_BYTES = 64 * 1024
# The requests answered here, and those answered alongside others, as in
# ``calkit.browser_link``
REQUEST_TYPES = (
    "office.projects",
    "office.deck",
    "office.readFile",
    "office.source",
    "office.isFromProject",
    "office.addExportStage",
    "office.addPresentation",
    "office.findComponents",
)
# The browser link's requests the add-in sends, and the jobs it starts
BROWSER_LINK_REQUEST_TYPES = (
    "ping",
    "checkouts.get",
    "project.status",
    "project.pipeline",
    "project.provenance",
    "project.figures",
    "project.contentPaths",
    "project.open",
    "project.openInApp",
    "job.start",
    "job.get",
)
JOB_KINDS = ("run", "save")
CONCURRENT_REQUEST_TYPES = (
    "office.projects",
    "office.deck",
    "office.readFile",
    "office.source",
    "office.isFromProject",
    "office.findComponents",
)
# How long a connection may sit idle, or take to start TLS
CONNECTION_TIMEOUT_SECONDS = 30
CA_NAME = "Calkit local link CA"
# Apple refuses a server certificate valid for longer, even from a root
# someone added
CERT_DAYS = 397
CA_DAYS = 10 * 365
# A certificate this close to expiring is issued again from the CA
CERT_RENEW_DAYS = 30
# Where office-addin-dev-certs, which the add-in's dev setup runs, puts its
# certificate, already trusted on a machine that ran it
DEV_CERTS_DIR = ".office-addin-dev-certs"
LAUNCH_AGENT_LABEL = "io.calkit.office-link"
# Where PowerPoint on macOS looks for sideloaded manifests
MACOS_SIDELOAD_DIR = (
    "Library/Containers/com.microsoft.Powerpoint/Data/Documents/wef"
)
# Where Office on Windows looks for sideloaded manifests, by add-in ID
WINDOWS_DEVELOPER_KEY = "Software\\Microsoft\\Office\\16.0\\WEF\\Developer"
MANIFEST_NS = "http://schemas.microsoft.com/office/appforoffice/1.1"


def get_link_dir() -> str:
    """Where the link keeps its certificates, manifest, and log."""
    return os.path.join(
        calkit.get_user_home(),
        ".calkit",
        f"office-link{calkit.get_env_suffix()}",
    )


def get_origin(url: str) -> str:
    """The origin of a URL, as a browser sends it in ``Origin``."""
    from urllib.parse import urlsplit

    parts = urlsplit(url.strip())
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}"


def get_allowed_origins() -> set[str]:
    """The origins of pages the link answers: the add-in's dev server,
    calkit.io, the hub in use, and any in ``CALKIT_OFFICE_ORIGINS``,
    comma-separated, keeping only HTTPS ones, since Office loads add-ins
    only over HTTPS.
    """
    import calkit.hub

    urls = [DEV_ORIGIN, calkit.hub.DEFAULT_HUB_URL]
    try:
        urls.append(calkit.hub.get_hub_url())
    except Exception:
        pass
    urls += os.environ.get(ORIGINS_ENV_VAR, "").split(",")
    origins = {get_origin(url) for url in urls if url.strip()}
    return {origin for origin in origins if origin.startswith("https://")}


def get_checkout_path(project: Any) -> str:
    """The checkout of a project, given as ``owner/name``, requests use."""
    from calkit.browser_link import get_checkout_paths, split_project

    owner, name = split_project(project)
    paths = get_checkout_paths(owner, name)
    if not paths:
        raise ValueError(f"{owner}/{name} isn't on this machine")
    return paths[0]


def get_deck(url: Any) -> dict:
    """What's known here about a deck open in PowerPoint, from its
    ``Office.context.document.url``: a path or ``file://`` URL for one on
    this machine, or an https one for one in OneDrive or SharePoint, which
    isn't ``local``.

    For one in a project, i.e., under a folder with a calkit.yaml, it's the
    project's ``root`` and name, the deck's path in it, the stages that
    export it, whether it's one of its presentations, and its page on the
    hub, if it's there. That checkout is the one used for the project from
    now on, as if chosen with ``checkouts.choose``.
    """
    import posixpath
    import time
    from urllib.parse import urlsplit
    from urllib.request import url2pathname

    import calkit.dvc
    import calkit.hub
    from calkit.browser_link import (
        get_checkout_paths,
        get_checkouts_key,
        remember_checkout,
        set_checkouts_found,
        split_project,
    )

    if not isinstance(url, str) or not url.strip():
        raise ValueError("Deck not saved")
    url = url.strip()
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    # A Windows path's drive reads as a scheme
    if scheme == "file":
        path = url2pathname(
            parts.path
            if parts.netloc in ("", "localhost")
            else f"//{parts.netloc}{parts.path}"
        )
    elif scheme == "" or len(scheme) == 1:
        path = url
    else:
        return {"local": False}
    if not os.path.isabs(path):
        raise ValueError(f"Can't find deck at {url}")
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise ValueError(f"{path} isn't on this machine")
    deck: dict[str, Any] = {
        "local": True,
        "path": path,
        "root": None,
        "rel_path": None,
        "project": None,
        "export_stages": [],
        "in_presentations": False,
        "hub_url": None,
    }
    folder = os.path.dirname(path)
    while not os.path.isfile(os.path.join(folder, "calkit.yaml")):
        if os.path.dirname(folder) == folder:
            return deck
        folder = os.path.dirname(folder)
    root = os.path.realpath(folder)
    rel_path = os.path.relpath(path, folder).replace(os.sep, "/")
    ck_info = calkit.load_calkit_info(wdir=root, read_only=True)
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    try:
        project: str | None = calkit.detect_project_name(wdir=root)
    except Exception:
        project = None
    deck |= {
        "root": root,
        "rel_path": rel_path,
        "project": project,
        "export_stages": [
            name
            for name, stage in stages.items()
            if isinstance(stage, dict)
            and stage.get("kind") == "pptx-export"
            and posixpath.normpath(str(stage.get("source_path"))) == rel_path
        ],
        "in_presentations": any(
            isinstance(p, dict)
            and posixpath.normpath(str(p.get("path"))) == rel_path
            for p in ck_info.get("presentations") or []
        ),
    }
    if project is None:
        return deck
    # On the hub if its DVC storage is, since an owner and name alone, e.g.,
    # from a GitHub remote, don't put it there
    try:
        base_url = calkit.hub.get_base_url()
        if any(
            calkit.dvc.is_on_hub(remote_url, base_url)
            for remote_url in calkit.dvc.get_remotes(wdir=root).values()
        ):
            deck["hub_url"] = (
                calkit.hub.get_hub_url().rstrip("/") + "/" + project
            )
    except Exception:
        pass
    try:
        owner, name = split_project(project)
    except ValueError:
        return deck
    # Found from now on, e.g., in a folder that isn't searched, and used
    # for requests about the project
    paths = get_checkout_paths(owner, name)
    if root not in paths:
        calkit.record_project_path(root)
        set_checkouts_found(
            get_checkouts_key(owner, name),
            [time.time(), sorted(paths + [root])],
        )
    if get_checkout_paths(owner, name)[0] != root:
        remember_checkout(owner, name, root)
    return deck


def read_file(wdir: str, path: Any) -> dict:
    """A file in a checkout, base64-encoded, refusing one outside it, e.g.,
    through a symlink, or in Git's own folder.
    """
    import base64

    import calkit.dvc
    from calkit.browser_link import get_project_path, is_dvc_tracked

    rel_path = get_project_path(wdir, path, "file")
    if rel_path.split("/")[0] == ".git":
        raise ValueError(f"Can't read '{rel_path}'")
    full_path = os.path.join(wdir, *rel_path.split("/"))
    if os.path.isdir(full_path):
        raise ValueError(f"'{rel_path}' is a folder")
    if not os.path.isfile(full_path):
        lock_out_paths = [
            out["path"].rstrip("/")
            for stage in calkit.dvc.read_lock_stages(wdir=wdir).values()
            if isinstance(stage, dict)
            for out in stage.get("outs") or []
            if isinstance(out, dict) and isinstance(out.get("path"), str)
        ]
        if is_dvc_tracked(wdir, rel_path) or any(
            rel_path == p or rel_path.startswith(p + "/")
            for p in lock_out_paths
        ):
            raise ValueError(
                f"'{rel_path}' is stored with DVC and not pulled here; "
                "run 'calkit pull'"
            )
        raise ValueError(f"'{rel_path}' isn't in the project")
    size = os.path.getsize(full_path)
    if size > MAX_FILE_BYTES:
        raise ValueError(
            f"'{rel_path}' is over {MAX_FILE_BYTES // 1024 // 1024} MB"
        )
    with open(full_path, "rb") as f:
        content = base64.b64encode(f.read()).decode("ascii")
    return {"content": content, "size": size}


def add_deck_export_stage(wdir: str, path: Any) -> dict:
    """Add a stage exporting a deck to a PDF beside it, as the browser
    link's ``project.addExportStage`` does, committed, refusing a deck a
    stage already exports.
    """
    import posixpath

    import calkit.export
    from calkit.browser_link import add_export_stage, get_project_path

    rel_path = get_project_path(wdir, path, "deck")
    stem, ext = posixpath.splitext(rel_path)
    if ext.lower() not in calkit.export.POWERPOINT.source_exts:
        raise ValueError(f"'{rel_path}' isn't a PowerPoint file")
    ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for name, stage in stages.items():
        if (
            isinstance(stage, dict)
            and stage.get("kind") == "pptx-export"
            and posixpath.normpath(str(stage.get("source_path"))) == rel_path
        ):
            raise ValueError(f"Stage '{name}' already exports '{rel_path}'")
    output = stem + ".pdf"
    added = add_export_stage(
        wdir,
        {
            "source": rel_path,
            "output": output,
            "all_slides": True,
            # Committed with it if it isn't yet, so it can run elsewhere
            "files": [{"path": rel_path}],
        },
    )
    return added | {"output": output}


def add_presentation(wdir: str, path: Any, title: Any = None) -> dict:
    """List a deck in calkit.yaml's presentations, committed, returning the
    entry written.
    """
    import posixpath

    from calkit.browser_link import (
        commit_change,
        get_project_path,
        is_dvc_tracked,
    )
    from calkit.models.core import Presentation

    rel_path = get_project_path(wdir, path, "deck")
    if not (
        os.path.isfile(os.path.join(wdir, rel_path))
        or is_dvc_tracked(wdir, rel_path)
    ):
        raise ValueError(f"'{rel_path}' isn't in the project")
    entry = {"path": rel_path, "kind": "slides"}
    if title is not None:
        if not isinstance(title, str) or not title.strip():
            raise ValueError("A title must be a string")
        entry["title"] = title.strip()
    Presentation.model_validate(entry)
    ck_info = calkit.load_calkit_info(wdir=wdir)
    presentations = ck_info.get("presentations") or []
    if any(
        isinstance(p, dict)
        and posixpath.normpath(str(p.get("path"))) == rel_path
        for p in presentations
    ):
        raise ValueError(f"'{rel_path}' is already a presentation")
    ck_info["presentations"] = presentations + [entry]
    commit_change(
        wdir,
        ck_info,
        lambda: [],
        f"Add presentation {rel_path}",
        compile_pipeline=False,
    )
    return entry


def find_deck_links(wdir: str, content: Any) -> dict:
    """What a deck, sent base64-encoded as it's open, e.g., with unsaved
    changes, shows from a checkout's files without being linked to them,
    as ``calkit.pptx_links.find_links`` finds it.
    """
    import base64
    import binascii
    import tempfile

    from calkit.pptx_links import find_links

    if not isinstance(content, str) or not content:
        raise ValueError("The deck's content is required")
    try:
        data = base64.b64decode(content, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("The deck's content isn't base64") from None
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(
            f"The deck is over {MAX_FILE_BYTES // 1024 // 1024} MB"
        )
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "deck.pptx")
        with open(path, "wb") as f:
            f.write(data)
        found = find_links(path, project_dir=wdir)
    return {"suggestions": [s.to_dict() for s in found]}


def get_reply(msg: dict) -> dict:
    """Answer a request from the add-in, shaped as the browser link's
    replies are, with those of its requests the add-in sends answered by
    it, and these here:

    - ``office.projects``: the ``projects`` on this machine that have an
      owner, as ``calkit.list_projects`` gives them.
    - ``office.deck``: what's known about a deck from its ``url``, as
      ``get_deck`` says.
    - ``office.readFile``: a file at ``path`` in a ``project``'s checkout,
      as ``content``, base64-encoded, and ``size``.
    - ``office.source``: what to record on a shape showing the file at
      ``path`` in a ``project``'s checkout, as
      ``calkit.presentations.get_file_source`` gives it.
    - ``office.isFromProject``: whether what a deck shows from the project
      ``linked`` names, by its URI, recorded as ``sources``, is from
      ``project``'s checkout, e.g., since it was renamed.
    - ``office.addExportStage``: add a stage exporting the deck at ``path``
      to a PDF beside it.
    - ``office.addPresentation``: list the deck at ``path`` in the
      project's presentations, with a ``title`` if given.
    - ``office.findComponents``: what the deck sent as ``content``,
      base64-encoded, shows from a ``project``'s files, as ``suggestions``.
    """
    from calkit.browser_link import get_reply as get_browser_link_reply

    kind = msg.get("type")
    req_id = msg.get("id")
    if kind in BROWSER_LINK_REQUEST_TYPES:
        if kind == "job.start" and msg.get("kind") not in JOB_KINDS:
            return {
                "id": req_id,
                "ok": False,
                "error": f"Unsupported job: {msg.get('kind')}",
            }
        return get_browser_link_reply(msg)
    if kind not in REQUEST_TYPES:
        return {
            "id": req_id,
            "ok": False,
            "error": f"Unknown request type {kind!r}",
        }
    try:
        if kind == "office.projects":
            # One without an owner can't be named in a link
            result = {
                "projects": [
                    p for p in calkit.list_projects() if p["owner"] is not None
                ]
            }
        elif kind == "office.deck":
            result = get_deck(msg.get("url"))
        elif kind == "office.readFile":
            result = read_file(
                get_checkout_path(msg.get("project")), msg.get("path")
            )
        elif kind == "office.source":
            from calkit.browser_link import get_project_path
            from calkit.presentations import get_file_source

            wdir = get_checkout_path(msg.get("project"))
            result = get_file_source(
                get_project_path(wdir, msg.get("path"), "file"), wdir
            )
        elif kind == "office.isFromProject":
            from calkit.presentations import is_from_project, parse_project_uri

            linked = parse_project_uri(str(msg.get("linked") or ""))
            if linked is None:
                raise ValueError("A project is needed")
            sources = msg.get("sources")
            result = {
                "from_project": is_from_project(
                    linked,
                    [s for s in sources if isinstance(s, dict)]
                    if isinstance(sources, list)
                    else [],
                    get_checkout_path(msg.get("project")),
                )
            }
        elif kind == "office.findComponents":
            result = find_deck_links(
                get_checkout_path(msg.get("project")), msg.get("content")
            )
        elif kind == "office.addExportStage":
            result = add_deck_export_stage(
                get_checkout_path(msg.get("project")), msg.get("path")
            )
        else:
            result = add_presentation(
                get_checkout_path(msg.get("project")),
                msg.get("path"),
                msg.get("title"),
            )
    except Exception as e:
        return {"id": req_id, "ok": False, "error": str(e)}
    return {"id": req_id, "ok": True, "result": result}


def make_server(
    port: int = DEFAULT_PORT,
    origins: set[str] | None = None,
    cert_paths: tuple[str, str] | None = None,
) -> Any:
    """The link's server, on ``localhost``, not yet serving, answering
    pages from ``origins``, the allowed ones unless given, over TLS with a
    certificate and key, the ones found here unless given.

    Each request is answered in a thread of its own, though those not
    answered alongside others take turns, as the browser link's do, since
    some change the working directory.
    """
    import http.server
    import ssl
    import threading

    from calkit.browser_link import (
        CONCURRENT_REQUEST_TYPES as BROWSER_CONCURRENT_REQUEST_TYPES,
    )

    if origins is None:
        origins = get_allowed_origins()
    if cert_paths is None:
        cert_paths = get_cert_paths()
    if cert_paths is None:
        raise ValueError(
            "No certificate for localhost; set one up with "
            "'calkit office link install'"
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*cert_paths)
    turn_lock = threading.Lock()
    allowed = set(origins)

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = CONNECTION_TIMEOUT_SECONDS

        def get_allowed_origin(self) -> str | None:
            origin = self.headers.get("Origin")
            return origin if origin in allowed else None

        def reply(
            self,
            status: int,
            body: dict | None = None,
            origin: str | None = None,
            headers: dict[str, str] = {},
        ) -> None:
            data = json.dumps(body).encode() if body is not None else b""
            self.send_response(status)
            if origin is not None:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header(
                    "Access-Control-Allow-Private-Network", "true"
                )
                self.send_header("Vary", "Origin")
            for name, value in headers.items():
                self.send_header(name, value)
            if data:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self) -> None:
            origin = self.get_allowed_origin()
            if origin is None:
                self.close_connection = True
                self.reply(403)
                return
            self.reply(
                204,
                origin=origin,
                headers={
                    "Access-Control-Allow-Methods": "POST, OPTIONS",
                    "Access-Control-Allow-Headers": "content-type",
                    "Access-Control-Max-Age": "600",
                },
            )

        def discard_body(self) -> None:
            # A body left unread can reset the connection before the reply
            # is read, so a small one is read first
            try:
                n_bytes = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return
            if 0 < n_bytes <= DISCARD_BYTES:
                self.rfile.read(n_bytes)

        def do_POST(self) -> None:
            origin = self.get_allowed_origin()
            if origin is None:
                self.close_connection = True
                self.discard_body()
                self.reply(403)
                return
            try:
                n_bytes = int(self.headers.get("Content-Length", ""))
            except ValueError:
                n_bytes = -1
            if not 0 <= n_bytes <= MAX_REQUEST_BYTES or self.path != "/":
                # What's left of the body isn't read, so it can't be reused
                self.close_connection = True
                self.discard_body()
                error = (
                    "Not found"
                    if self.path != "/"
                    else f"A request can't be over {MAX_REQUEST_BYTES} bytes"
                )
                self.reply(
                    404 if self.path != "/" else 413,
                    {"id": None, "ok": False, "error": error},
                    origin=origin,
                )
                return
            try:
                msg = json.loads(self.rfile.read(n_bytes))
                if not isinstance(msg, dict):
                    raise ValueError("A message must be a JSON object")
            except ValueError as e:
                self.reply(
                    400, {"id": None, "ok": False, "error": str(e)}, origin
                )
                return
            if msg.get("type") in (
                BROWSER_CONCURRENT_REQUEST_TYPES + CONCURRENT_REQUEST_TYPES
            ):
                reply = get_reply(msg)
            else:
                with turn_lock:
                    reply = get_reply(msg)
            self.reply(200, reply, origin=origin)

        def log_request(self, code: Any = "-", size: Any = "-") -> None:
            # Only errors are logged, since the add-in polls jobs
            pass

    class Server(http.server.ThreadingHTTPServer):
        daemon_threads = True

        def finish_request(self, request: Any, client_address: Any) -> None:
            # TLS starts in the request's thread, so a client that never
            # finishes it holds up no one else
            request.settimeout(CONNECTION_TIMEOUT_SECONDS)
            try:
                tls = context.wrap_socket(request, server_side=True)
            except OSError:
                return
            try:
                super().finish_request(tls, client_address)
            finally:
                tls.close()

    return Server(("127.0.0.1", port), Handler)


def serve(port: int = DEFAULT_PORT) -> bool:
    """Answer the add-in until stopped, or until Calkit is upgraded under
    it, returning whether it was, so the new version can take over.
    """
    import errno
    import threading

    try:
        server = make_server(port)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            raise ValueError(
                f"Port {port} is in use, e.g., by a link already running"
            )
        raise
    upgraded = threading.Event()

    def watch_version() -> None:
        from calkit.hub.link import get_installed_version

        while not upgraded.wait(UPGRADE_CHECK_SECONDS):
            installed = get_installed_version()
            if installed is not None and installed != calkit.__version__:
                upgraded.set()
                server.shutdown()

    threading.Thread(target=watch_version, daemon=True).start()
    print(f"Link running at https://localhost:{port}", flush=True)
    with server:
        server.serve_forever()
    return upgraded.is_set()


def read_cert_expiry(path: str) -> Any:
    """When a PEM certificate expires, as an aware datetime."""
    from cryptography import x509

    with open(path, "rb") as f:
        return x509.load_pem_x509_certificate(f.read()).not_valid_after_utc


def get_own_cert_paths() -> dict[str, str]:
    """Where the link's own CA and localhost certificate and keys are."""
    link_dir = get_link_dir()
    return {
        name: os.path.join(link_dir, f"{name.replace('_', '.')}")
        for name in ("ca_crt", "ca_key", "localhost_crt", "localhost_key")
    }


def get_cert_paths() -> tuple[str, str] | None:
    """The certificate and key the link serves with: its own, issued again
    when close to expiring, else office-addin-dev-certs', unless expired,
    else None.
    """
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    own = get_own_cert_paths()
    if all(os.path.isfile(p) for p in own.values()):
        if read_cert_expiry(own["localhost_crt"]) - now < timedelta(
            days=CERT_RENEW_DAYS
        ):
            make_certs()
        return own["localhost_crt"], own["localhost_key"]
    dev_dir = os.path.join(calkit.get_user_home(), DEV_CERTS_DIR)
    crt_path = os.path.join(dev_dir, "localhost.crt")
    key_path = os.path.join(dev_dir, "localhost.key")
    if (
        os.path.isfile(crt_path)
        and os.path.isfile(key_path)
        and read_cert_expiry(crt_path) > now
    ):
        return crt_path, key_path
    return None


def make_certs() -> dict[str, str]:
    """Make the link's own CA, unless it's there, and a localhost
    certificate from it, returning their paths.

    The CA can only vouch for localhost, so its key, kept here, can't be
    used to impersonate any other site.
    """
    import ipaddress
    from datetime import datetime, timedelta, timezone

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    def write_key(path: str, key: Any) -> None:
        data = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
        if os.path.exists(path):
            os.remove(path)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)

    def write_cert(path: str, cert: Any) -> None:
        with open(path, "wb") as f:
            f.write(cert.public_bytes(serialization.Encoding.PEM))

    paths = get_own_cert_paths()
    os.makedirs(get_link_dir(), exist_ok=True)
    now = datetime.now(timezone.utc)
    hosts = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        x509.IPAddress(ipaddress.ip_address("::1")),
    ]
    if os.path.isfile(paths["ca_crt"]) and os.path.isfile(paths["ca_key"]):
        with open(paths["ca_key"], "rb") as f:
            ca_key: Any = serialization.load_pem_private_key(f.read(), None)
        with open(paths["ca_crt"], "rb") as f:
            ca_cert = x509.load_pem_x509_certificate(f.read())
    else:
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, CA_NAME)])
        ca_cert = (
            x509.CertificateBuilder()
            .subject_name(ca_name)
            .issuer_name(ca_name)
            .public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=CA_DAYS))
            .add_extension(
                x509.BasicConstraints(ca=True, path_length=0), critical=True
            )
            .add_extension(
                x509.KeyUsage(
                    digital_signature=False,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.NameConstraints(
                    permitted_subtrees=[
                        x509.DNSName("localhost"),
                        x509.IPAddress(ipaddress.ip_network("127.0.0.1/32")),
                        x509.IPAddress(ipaddress.ip_network("::1/128")),
                    ],
                    excluded_subtrees=None,
                ),
                critical=False,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )
        write_key(paths["ca_key"], ca_key)
        write_cert(paths["ca_crt"], ca_cert)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        )
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=CERT_DAYS))
        .add_extension(x509.SubjectAlternativeName(hosts), critical=False)
        .add_extension(
            x509.BasicConstraints(ca=False, path_length=None), critical=True
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(
                ca_key.public_key()
            ),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    write_key(paths["localhost_key"], key)
    write_cert(paths["localhost_crt"], cert)
    return paths


def get_keychain_path() -> str:
    return os.path.join(
        calkit.get_user_home(), "Library", "Keychains", "login.keychain-db"
    )


def get_trust_cmds(ca_path: str) -> list[list[str]]:
    """The commands that trust the link's CA for this user, each asking
    first, or none where Calkit can't, e.g., on Linux.
    """
    if sys.platform == "darwin":
        return [
            ["security", "add-trusted-cert", "-r", "trustRoot", "-k"]
            + [get_keychain_path(), ca_path]
        ]
    if sys.platform == "win32":
        return [["certutil", "-user", "-addstore", "Root", ca_path]]
    return []


def ca_trusted(ca_path: str) -> bool | None:
    """Whether this user trusts the link's CA, so it needn't be trusted
    again, which asks for a password, or None where Calkit can't tell,
    e.g., on Linux.
    """
    import subprocess

    from cryptography import x509

    if sys.platform == "darwin":
        cmd = ["security", "verify-cert", "-c", ca_path]
    elif sys.platform == "win32":
        with open(ca_path, "rb") as f:
            cert = x509.load_pem_x509_certificate(f.read())
        serial = format(cert.serial_number, "x")
        cmd = ["certutil", "-user", "-verifystore", "Root", serial]
    else:
        return None
    return subprocess.run(cmd, capture_output=True).returncode == 0


def get_untrust_cmds(ca_path: str) -> list[list[str]]:
    """The commands that stop trusting the link's CA and remove it."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes

    with open(ca_path, "rb") as f:
        cert = x509.load_pem_x509_certificate(f.read())
    if sys.platform == "darwin":
        return [
            ["security", "remove-trusted-cert", ca_path],
            ["security", "delete-certificate", "-Z"]
            + [cert.fingerprint(hashes.SHA1()).hex().upper()]
            + [get_keychain_path()],
        ]
    if sys.platform == "win32":
        return [
            ["certutil", "-user", "-delstore", "Root"]
            + [format(cert.serial_number, "x")]
        ]
    return []


def get_linux_trust_text(ca_path: str) -> str:
    """How to trust the link's CA on Linux, where it differs by browser and
    distribution.
    """
    return (
        "Trust the certificate in your browser, e.g., for Chrome:\n"
        f"  certutil -d sql:$HOME/.pki/nssdb -A -t C,, -n '{CA_NAME}' "
        f"-i {ca_path}\n"
        "or for the whole system, e.g., on Debian or Ubuntu:\n"
        f"  sudo cp {ca_path} /usr/local/share/ca-certificates/calkit.crt\n"
        "  sudo update-ca-certificates"
    )


def read_manifest(source: str) -> tuple[str, str]:
    """The add-in's ID and manifest from a path or URL."""
    import xml.etree.ElementTree as ElementTree

    if source.startswith(("https://", "http://")):
        import requests

        resp = requests.get(source, timeout=30)
        resp.raise_for_status()
        text = resp.text
    else:
        with open(source, encoding="utf-8") as f:
            text = f.read()
    try:
        root = ElementTree.fromstring(text.encode("utf-8"))
    except ElementTree.ParseError as e:
        raise ValueError(f"{source} isn't an add-in manifest: {e}")
    id_el = root.find(f"{{{MANIFEST_NS}}}Id")
    manifest_id = (id_el.text or "").strip() if id_el is not None else ""
    if not manifest_id:
        raise ValueError(f"{source} isn't an add-in manifest")
    return manifest_id, text


def get_manifest_path() -> str:
    return os.path.join(get_link_dir(), "manifest.xml")


def get_sideload_path(manifest_id: str) -> str:
    return os.path.join(
        calkit.get_user_home(), MACOS_SIDELOAD_DIR, f"calkit-{manifest_id}.xml"
    )


def set_developer_manifest(manifest_id: str, path: str | None) -> None:
    """Register a manifest in Office's developer key on Windows, as
    office-addin-dev-settings does, or remove it with ``None``.
    """
    if sys.platform != "win32":
        raise ValueError("Office's developer key is only on Windows")
    import winreg

    with winreg.CreateKey(
        winreg.HKEY_CURRENT_USER, WINDOWS_DEVELOPER_KEY
    ) as k:
        if path is None:
            try:
                winreg.DeleteValue(k, manifest_id)
            except FileNotFoundError:
                pass
        else:
            winreg.SetValueEx(k, manifest_id, 0, winreg.REG_SZ, path)


def sideload(source: str) -> str | None:
    """Install the add-in's manifest from a path or URL in PowerPoint here,
    returning where, or None where it can't be, e.g., on Linux.
    """
    import shutil

    manifest_id, text = read_manifest(source)
    os.makedirs(get_link_dir(), exist_ok=True)
    manifest_path = get_manifest_path()
    # Another one's left behind, e.g., from another hub
    if os.path.isfile(manifest_path):
        unsideload()
    with open(manifest_path, "w", encoding="utf-8") as f:
        f.write(text)
    if sys.platform == "darwin":
        path = get_sideload_path(manifest_id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        shutil.copyfile(manifest_path, path)
        return path
    if sys.platform == "win32":
        set_developer_manifest(manifest_id, manifest_path)
        return manifest_path
    return None


def unsideload() -> None:
    """Remove the add-in's manifest installed by ``sideload``."""
    manifest_path = get_manifest_path()
    if not os.path.isfile(manifest_path):
        return
    manifest_id, _ = read_manifest(manifest_path)
    if sys.platform == "darwin":
        path = get_sideload_path(manifest_id)
        if os.path.isfile(path):
            os.remove(path)
    elif sys.platform == "win32":
        set_developer_manifest(manifest_id, None)
    os.remove(manifest_path)


def get_log_path() -> str:
    return os.path.join(get_link_dir(), "link.log")


def get_launch_agent_path() -> str:
    return os.path.join(
        calkit.get_user_home(),
        "Library",
        "LaunchAgents",
        f"{LAUNCH_AGENT_LABEL}.plist",
    )


def get_launch_agent_plist() -> dict:
    """The LaunchAgent that starts the link at login on macOS, and again
    if it stops with an error.
    """
    from calkit.core import get_calkit_cmd

    plist: dict[str, Any] = {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": get_calkit_cmd("calkit.office_link"),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "StandardOutPath": get_log_path(),
        "StandardErrorPath": get_log_path(),
    }
    # Origins allowed when it was installed, since launchd doesn't have the
    # shell's environment
    if os.environ.get(ORIGINS_ENV_VAR):
        plist["EnvironmentVariables"] = {
            ORIGINS_ENV_VAR: os.environ[ORIGINS_ENV_VAR]
        }
    return plist


def get_startup_script_path() -> str:
    return os.path.join(
        os.environ.get("APPDATA", ""),
        "Microsoft",
        "Windows",
        "Start Menu",
        "Programs",
        "Startup",
        "calkit-office-link.vbs",
    )


def get_startup_script_text() -> str:
    """A script in the Startup folder that starts the link at login on
    Windows, without a window.
    """
    from calkit.core import get_calkit_cmd

    cmd = get_calkit_cmd("calkit.office_link")
    pythonw = os.path.join(os.path.dirname(cmd[0]), "pythonw.exe")
    if os.path.isfile(pythonw):
        cmd[0] = pythonw
    # Each argument quoted, with quotes doubled inside a VBScript string
    line = " ".join(f'""{arg}""' for arg in cmd)
    return f'CreateObject("WScript.Shell").Run "{line}", 0, False\r\n'


def get_login_path() -> str | None:
    """What starts the link at login, if anything does."""
    if sys.platform == "darwin":
        path = get_launch_agent_path()
    elif sys.platform == "win32":
        path = get_startup_script_path()
    else:
        return None
    return path if os.path.isfile(path) else None


def get_status(port: int = DEFAULT_PORT) -> dict[str, Any]:
    """What's set up for the add-in here, and the version of Calkit the
    link runs, or why it didn't answer.
    """
    import http.client
    import ssl

    cert_paths = get_cert_paths()
    manifest_path = get_manifest_path()
    addin_path = None
    if os.path.isfile(manifest_path):
        addin_path = manifest_path
        if sys.platform == "darwin":
            addin_path = get_sideload_path(read_manifest(manifest_path)[0])
    status: dict[str, Any] = {
        "cert_path": cert_paths[0] if cert_paths else None,
        "addin_path": addin_path,
        "login_path": get_login_path(),
        "version": None,
        "error": None,
    }
    # Checked against the CA beside the certificate, as Calkit's own and
    # the add-in's dev setup's are, rather than the system's, which Python
    # doesn't read
    ca_path = (
        os.path.join(os.path.dirname(cert_paths[0]), "ca.crt")
        if cert_paths
        else None
    )
    context = ssl.create_default_context(
        cafile=ca_path if ca_path and os.path.isfile(ca_path) else None
    )
    conn = http.client.HTTPSConnection(
        "localhost", port, context=context, timeout=5
    )
    try:
        conn.request(
            "POST",
            "/",
            body=json.dumps({"id": 1, "type": "ping"}),
            headers={"Content-Type": "application/json", "Origin": DEV_ORIGIN},
        )
        resp = conn.getresponse()
        reply = json.loads(resp.read() or b"{}")
        status["version"] = (reply.get("result") or {}).get("version")
        if status["version"] is None:
            status["error"] = f"Link answered {resp.status}"
    except (OSError, ValueError) as e:
        status["error"] = f"Link not running: {e}"
    finally:
        conn.close()
    return status


def start_at_login() -> str | None:
    """Start the link now and at each login, returning what starts it, or
    None where Calkit can't, e.g., on Linux.
    """
    import plistlib
    import subprocess

    os.makedirs(get_link_dir(), exist_ok=True)
    if sys.platform == "darwin":
        path = get_launch_agent_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            plistlib.dump(get_launch_agent_plist(), f)
        domain = f"gui/{os.getuid()}"
        # One loaded before, e.g., with another Python, is replaced
        subprocess.run(
            ["launchctl", "bootout", f"{domain}/{LAUNCH_AGENT_LABEL}"],
            capture_output=True,
        )
        res = subprocess.run(
            ["launchctl", "bootstrap", domain, path],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise ValueError(
                "Couldn't start the link: "
                + (res.stderr or res.stdout).strip()
            )
        return path
    if sys.platform == "win32":
        stop()
        path = get_startup_script_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", newline="") as f:
            f.write(get_startup_script_text())
        subprocess.Popen(["wscript", path])
        return path
    return None


def stop() -> list[int]:
    """Stop any link running here, returning their process IDs."""
    import psutil

    stopped = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        cmdline = proc.info.get("cmdline") or []
        # As get_calkit_cmd runs it, with -m or, on older Pythons, -c
        if proc.info["pid"] == os.getpid() or not any(
            arg == "calkit.office_link"
            or "run_module('calkit.office_link'" in arg
            for arg in cmdline
        ):
            continue
        try:
            proc.terminate()
            stopped.append(proc.info["pid"])
        except psutil.Error:
            continue
    return stopped


def stop_at_login() -> None:
    """Stop the link, and stop starting it at login."""
    import subprocess

    if sys.platform == "darwin":
        subprocess.run(
            [
                "launchctl",
                "bootout",
                f"gui/{os.getuid()}/{LAUNCH_AGENT_LABEL}",
            ],
            capture_output=True,
        )
        if os.path.isfile(get_launch_agent_path()):
            os.remove(get_launch_agent_path())
    elif sys.platform == "win32":
        if os.path.isfile(get_startup_script_path()):
            os.remove(get_startup_script_path())
    stop()


def main() -> None:
    import errno

    # Started without a console, e.g., with pythonw at login, there's
    # nowhere for errors to go but the log
    if sys.stdout is None or sys.stderr is None:
        os.makedirs(get_link_dir(), exist_ok=True)
        log = open(get_log_path(), "a", buffering=1)
        sys.stdout = sys.stderr = log
    try:
        upgraded = serve()
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        # One already running needs no other, so it isn't started again
        in_use = isinstance(e.__context__, OSError) and (
            e.__context__.errno == errno.EADDRINUSE
        )
        sys.exit(0 if in_use else 1)
    if upgraded:
        restart()


def restart() -> None:
    """Replace this process with a link running the Calkit installed now,
    keeping its process ID, so launchd still tracks it; Windows has no
    exec, so a new process is started instead.
    """
    from calkit.core import get_calkit_cmd

    cmd = get_calkit_cmd("calkit.office_link")
    print("Calkit upgraded; restarting", flush=True)
    if sys.platform == "win32":
        from calkit.upgrade import _popen_detached

        _popen_detached(cmd, log_fpath=get_log_path())
        return
    os.execv(cmd[0], cmd)


if __name__ == "__main__":
    main()

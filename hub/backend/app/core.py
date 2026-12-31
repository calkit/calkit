"""Core functionality that should to into the top-level namespace."""

import csv
import logging
import os
import posixpath
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

import yaml

# The CLI's round-trip YAML, so the hub writes calkit.yaml the same way
from calkit.core import ryaml  # noqa: F401

try:
    # libyaml-backed loader, several times faster than the pure-Python one.
    from yaml import CSafeLoader as _YamlLoader
except ImportError:  # pragma: no cover - depends on the libyaml build
    from yaml import SafeLoader as _YamlLoader

logger = logging.getLogger(__name__)


def configure_logging() -> None:
    """Log as JSON, so Loki can parse it, from ``INFO`` up.

    Called by each process that starts, rather than on import, since the
    first to add a handler to the root logger wins. ``force`` replaces any a
    dependency added already.
    """
    from pythonjsonlogger import jsonlogger

    handler = logging.StreamHandler()
    handler.setFormatter(
        jsonlogger.JsonFormatter(
            "%(asctime)s %(name)s %(levelname)s %(message)s"
        )
    )
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)


def get_cli_env() -> dict[str, str]:
    """The environment to run the calkit CLI in a project's checkout with:
    the hub's, with the project's ``.env`` ignored, since anyone who can push
    to the project writes it, and no upgrade check.
    """
    return {
        **os.environ,
        "CALKIT_NO_DOTENV": "1",
        "CALKIT_AUTO_UPGRADE": "no-check",
    }


def load_yaml_fast(data: str | bytes) -> Any:
    """Parse YAML we only read from and never write back.

    ``ryaml`` is a ruamel round-trip parser: it preserves comments, quoting
    and key order so a file can be re-serialized faithfully, and pays for
    that in speed. Anything we merely inspect (dvc.lock, dvc.yaml) should
    come through here instead. On a 1.4 MB dvc.lock that is ~0.4s against
    ~3.2s, which is the difference between a page load and a page wait.
    """
    return yaml.load(data, Loader=_YamlLoader)


def normalize_artifact_path(path: str) -> str:
    """Normalize an artifact path to the form Git and DVC key on.

    Paths in ``calkit.yaml`` are hand-written or come straight off the
    command line, so they can carry a leading ``./`` or a trailing slash,
    while the Git tree, ``dvc.lock`` outs and object storage all key on
    clean relative POSIX paths. Without this, a publication declared as
    ``./paper/main.pdf`` never matches its ``paper/main.pdf`` DVC out and
    the hub reports it as having no content.

    Returns an empty string for a path that resolves to the repo root.
    """
    if not path:
        return path
    normalized = posixpath.normpath(path)
    return "" if normalized == "." else normalized


def title_from_path(path: str) -> str:
    """Derive a human-readable title from an artifact's file name."""
    # Repo paths are always Posix, so parse them as such regardless of host OS.
    stem = posixpath.splitext(posixpath.basename(path))[0]
    return stem.replace("_", " ").replace("-", " ").capitalize()


def get_title_from_text(text: str, path: str) -> str | None:
    """A document's title as it gives it: front matter's ``title`` or its
    first heading in Markdown or Quarto, ``\\title`` in LaTeX, or Typst's
    ``#set document(title: ...)`` or first heading, or None.
    """
    import json

    ext = posixpath.splitext(path)[1].lower()
    title: str | None = None
    if ext in (".md", ".markdown", ".qmd"):
        front = re.match(r"---\r?\n(.*?)\r?\n---\s*\n", text, re.S)
        if front:
            try:
                data = ryaml.load(front.group(1))
            except Exception:
                data = None
            if isinstance(data, dict) and isinstance(data.get("title"), str):
                title = data["title"]
        if title is None:
            body = text[front.end() :] if front else text
            heading = re.search(r"^#\s+(.+?)\s*#*\s*$", body, re.M)
            title = heading.group(1) if heading else None
    elif ext == ".tex":
        start = re.search(r"\\title\s*(?:\[[^\]]*\])?\s*\{", text)
        if start:
            depth, i = 1, start.end()
            while i < len(text) and depth:
                depth += {"{": 1, "}": -1}.get(text[i], 0)
                i += 1
            if not depth:
                raw = text[start.end() : i - 1]
                # Without line breaks, escapes, commands, or braces
                raw = re.sub(r"\\\\(\[[^\]]*\])?", " ", raw)
                raw = re.sub(r"\\([%&_#$])", r"\1", raw)
                raw = re.sub(r"\\[a-zA-Z]+\*?", "", raw)
                title = re.sub(r"[{}~]", " ", raw)
    elif ext == ".typ":
        set_title = re.search(
            r'#set\s+document\([^)]*?title:\s*("(?:[^"\\]|\\.)*")', text
        )
        if set_title:
            try:
                title = json.loads(set_title.group(1))
            except ValueError:
                title = None
        if title is None:
            heading = re.search(r"^=\s+(.+?)\s*$", text, re.M)
            title = heading.group(1) if heading else None
    title = " ".join((title or "").split())
    return title or None


CATEGORIES_SINGULAR_TO_PLURAL = {
    "figure": "figures",
    "dataset": "datasets",
    "publication": "publications",
    "notebook": "notebooks",
    "environment": "environments",
    "references": "references",
    "software": "software",
}
CATEGORIES_PLURAL_TO_SINGULAR = {
    v: k for k, v in CATEGORIES_SINGULAR_TO_PLURAL.items()
}
# Names no account may take, since they'd collide with app routes or
# product vocabulary at the URL root
INVALID_ACCOUNT_NAMES = [
    "actions",
    "admin",
    "analytics",
    "anonymous",
    # OAuth callbacks live under /auth/{provider} so only this name is taken
    "auth",
    "browse",
    "calcs",
    "calculations",
    "checkout",
    "checks",
    "cloud",
    "clouds",
    # Collaboration across projects, and its vocabulary
    "collab",
    "collaborate",
    "collaboration",
    "comments",
    # The user's own machines, workspaces, and sessions
    "compute",
    "create",
    "data",
    "datasets",
    "delete",
    "discussion",
    "discussions",
    "docs",
    "documents",
    "email",
    "environments",
    "envs",
    # Events from elsewhere are delivered to /events/{source}
    "events",
    "explore",
    "figs",
    "figures",
    "git",
    "github",
    "history",
    "hub",
    "hubs",
    "join",
    "latex",
    # Access links, at /links#{token}
    "links",
    "login",
    # Kept for pages about the machines users link to the hub
    "machines",
    "new",
    "notifications",
    "organizations",
    "orgs",
    "pipeline",
    "pipelines",
    "posters",
    "presentations",
    # The hub's privacy policy
    "privacy",
    "projects",
    "publications",
    "pubs",
    "recover-password",
    "references",
    "register",
    "replicate",
    "replications",
    "repro",
    "repros",
    "reproduce",
    "reproductions",
    "research",
    "reset-password",
    "results",
    "science",
    "search",
    "settings",
    "signup",
    # Kept for short links
    "sl",
    "software",
    "sw",
    "task",
    "tasks",
    "teams",
    "templates",
    # The hub's terms of service
    "terms",
    "todo",
    "todos",
    "update",
    "user",
    "users",
    "verify-email",
    "work",
    "workflows",
    # Kept for pages about machines' workspaces
    "workspaces",
]

# Names reserved for organizations, so a user can't claim the product's
# own name as a personal account while hub operators can still create
# an org under it
ORG_ONLY_ACCOUNT_NAMES = ["calkit"]

# What an account may be named: GitHub's own rule for usernames, which also
# happens to be what is safe as a single directory under CLONE_ROOT. Without
# it ".." and "_shared" are both a signup away, and both name a directory
# that means something else (see ``app.git._clone_dir_segment``).
ACCOUNT_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ACCOUNT_NAME_RULE = (
    "Account names may use lowercase letters, numbers and single hyphens, "
    "and must start and end with a letter or number."
)


def account_name_is_valid(name: str) -> bool:
    """Whether ``name`` is allowed as an account name."""
    return bool(
        name
        and 2 <= len(name) <= 64
        and ACCOUNT_NAME_RE.fullmatch(name)
        and name not in INVALID_ACCOUNT_NAMES
    )


def sanitize_account_name(name: str) -> str:
    """Coerce ``name`` into the account-name shape, for names nobody chose.

    A name derived from an email address or a display name is not the
    user's choice, so it is cleaned up rather than rejected. A name they
    typed is checked instead -- see ``account_name_is_valid``.
    """
    cleaned = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return cleaned[:64].rstrip("-")


def utcnow() -> datetime:
    """Return a timezone-naive timestamp for now in UTC."""
    return datetime.now(UTC).replace(tzinfo=None)


def params_from_url(url: str) -> dict:
    parsed_url = urlparse(url)
    return parse_qs(parsed_url.query)


def web_url_or_none(url: Any) -> str | None:
    """Return ``url`` if it's an http(s) URL, so it's safe to render as a
    link, e.g., not ``javascript:``.
    """
    if not isinstance(url, str):
        return None
    try:
        scheme = urlparse(url).scheme
    except ValueError:
        return None
    return url if scheme in ("http", "https") else None


def read_last_line_from_file(fpath: str) -> str:
    with open(fpath, "rb") as file:
        file.seek(-2, os.SEEK_END)
        while file.read(1) != b"\n":
            file.seek(-2, os.SEEK_CUR)
        last_line = file.readline().decode()
    return last_line


def read_last_line_from_csv(fpath: str) -> list:
    last_line = read_last_line_from_file(fpath)
    row = csv.reader([last_line])
    return list(row)[0]

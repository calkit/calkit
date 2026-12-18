"""Notebooks that run in the browser."""

import functools
import json
import os
from urllib.parse import urlparse

from app.config import settings

# Made by hub/scripts/make-marimo-editor.py
MARIMO_EDITOR_PATH = os.path.join(
    os.path.dirname(__file__), "resources", "marimo-editor.html"
)
MARIMO_EDITOR_ORIGIN_PLACEHOLDER = '"__CALKIT_FRONTEND_ORIGIN__"'


def get_frontend_origin() -> str:
    """The origin the web app is served from."""
    url = urlparse(settings.frontend_host)
    if not url.scheme or not url.netloc:
        raise ValueError(
            f"FRONTEND_HOST is {settings.frontend_host!r}, not a URL like "
            "'https://calkit.io'"
        )
    return f"{url.scheme}://{url.netloc}"


@functools.cache
def get_marimo_editor_html() -> str:
    """A page that edits and runs a marimo notebook in the browser, given
    its code in the URL fragment, e.g., ``#code/<compressed>``.

    A fragment never reaches a server, so no project's code passes through
    the page's URL to us. What marimo saves is posted to the web app only.
    """
    with open(MARIMO_EDITOR_PATH, encoding="utf-8") as f:
        html = f.read()
    return html.replace(
        MARIMO_EDITOR_ORIGIN_PLACEHOLDER, json.dumps(get_frontend_origin())
    )

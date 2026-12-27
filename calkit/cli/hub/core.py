"""CLI for interacting with Calkit hubs."""

from __future__ import annotations

import os
from typing import Annotated

import typer

import calkit
from calkit.cli import raise_error
from calkit.cli.config import hub_config_app
from calkit.cli.hub.link import link_app

hub_app = typer.Typer(no_args_is_help=True)
hub_app.add_typer(
    hub_config_app,
    name="config",
    help="Work with per-hub credentials (tokens).",
)
hub_app.add_typer(
    link_app,
    name="link",
    help="Manage this machine's hub link, to work on it from a hub.",
)

_HUB_OPTION_HELP = (
    "URL of the hub to target, e.g., https://staging.calkit.io. Defaults "
    "to the working directory project's hub, if declared, else calkit.io."
)


def _use_hub(hub: str | None) -> None:
    """Point subsequent hub API calls at the requested instance.

    Only ``--hub`` is handled here. Without it, every command already
    resolves the same way (``CALKIT_HUB``, then the working directory
    project's declared ``hub``, then ``default_hub``, then calkit.io),
    and re-deriving that here is how the two used to disagree.
    """
    from calkit import config

    if hub is None:
        return
    if hub in ["test", "local", "staging", "production"]:
        raise_error("--hub takes a hub URL, e.g., https://staging.calkit.io")
    config.set_hub(hub)


@hub_app.command(name="get")
def get(
    endpoint: Annotated[str, typer.Argument(help="API endpoint")],
    hub: Annotated[
        str | None, typer.Option("--hub", help=_HUB_OPTION_HELP)
    ] = None,
):
    """Get a resource from the hub API."""
    _use_hub(hub)
    if not endpoint.startswith("/"):
        endpoint = "/" + endpoint
    try:
        resp = calkit.hub.get(endpoint)
        typer.echo(resp)
    except Exception as e:
        raise_error(str(e))


@hub_app.command(name="git-credential", hidden=True)
def git_credential(
    operation: Annotated[
        str, typer.Argument(help="What Git asks: get, store, or erase.")
    ],
) -> None:
    """Give Git a GitHub token from the hub, for repos set up with
    ``calkit.git.configure_github_credentials``.
    """
    import sys

    from calkit.cli import warn

    attrs = {}
    for line in sys.stdin:
        if not line.strip():
            break
        key, _, value = line.rstrip("\n").partition("=")
        attrs[key] = value
    # Storing and erasing are for helpers that keep what they're given
    if (
        operation != "get"
        or attrs.get("protocol") != "https"
        or attrs.get("host") != "github.com"
    ):
        return
    try:
        # Not long, since Git waits on it
        resp = calkit.hub.get(
            "/user/github-token",
            allow_login=False,
            max_retries=2,
            timeout=(5, 30),
        )
    except Exception as e:
        # Git carries on without, e.g., asking for a password
        warn(f"Couldn't get GitHub token from hub: {e}", err=True)
        return
    typer.echo(f"username=x-access-token\npassword={resp['access_token']}")


@hub_app.command(name="login")
def login(
    hub: Annotated[
        str | None, typer.Option("--hub", help=_HUB_OPTION_HELP)
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help=(
                "Force logging in again even if already authenticated. "
                "Will store a new token in your local config."
            ),
        ),
    ] = False,
):
    """Log in to a Calkit hub.

    First try a GET request to the /user endpoint to check if the user is
    already logged in. If not, perform OAuth device flow.
    """
    from requests.exceptions import HTTPError

    from calkit.core import is_tty

    _use_hub(hub)
    reason = None
    if not force:
        try:
            calkit.hub.get("/user")
            calkit.echo("Authenticated successfully ✅")
            calkit.usage.show_note()
            return
        except (ValueError, HTTPError) as e:
            # Any auth failure (no token, 401, 403) falls through to the
            # device flow so the user can re-authenticate. Other HTTP errors
            # (e.g. 5xx) are surfaced.
            if isinstance(e, HTTPError) and not any(
                code in str(e) for code in ("401", "403")
            ):
                raise_error(str(e))
            reason = str(e)
            # A token a GitHub Actions run got for a collaborator outside
            # the repo owner's org is refused here, but works for the repo's
            # projects
            if "Token only works for" in reason:
                calkit.echo("Authenticated successfully ✅")
                typer.echo(reason.removeprefix("403: "))
                return
    # Nobody is there to authorize a device in CI, where the flow would wait
    # until its code expired
    in_ci = os.getenv("CI", "").lower() not in ("", "0", "false")
    if in_ci and not is_tty():
        if reason and "hub login" not in reason:
            raise_error(f"Can't log in interactively in CI: {reason}")
        raise_error("Can't log in interactively in CI; set CALKIT_TOKEN")
    try:
        calkit.hub.run_device_flow()
    except calkit.hub.DeviceLoginError as e:
        raise_error(str(e))
    calkit.usage.show_note()

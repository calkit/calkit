"""Tests for the hub CLI."""

import os

import pytest
import typer
from requests.exceptions import HTTPError

import calkit.cli.hub.core as hub_cli
import calkit.config


def patch_hub(monkeypatch, **fakes) -> None:
    # The CLI calls the package's names, and the device flow core's own
    for module in (calkit.hub, calkit.hub.core):
        for name, fake in fakes.items():
            monkeypatch.setattr(module, name, fake)
    # Logging in is refused in CI, which the suite also runs in
    monkeypatch.delenv("CI", raising=False)


def test_use_hub(monkeypatch, tmp_dir):
    # Monkeypatch CALKIT_HUB first so its original value is restored on
    # teardown even though config.set_hub mutates os.environ directly
    monkeypatch.setenv("CALKIT_HUB", "https://calkit.io")
    # The suite runs with CALKIT_ENV=test, which is the one environment
    # name still honored, and it would short-circuit every check here
    monkeypatch.delenv("CALKIT_ENV", raising=False)
    # Environment names are the hub operator's vocabulary, not a hub
    with pytest.raises(typer.Exit):
        hub_cli._use_hub("staging")
    # A hub URL is taken as given, with or without a scheme, and a hub
    # nobody built in works the same as one that is
    hub_cli._use_hub("https://staging.calkit.io")
    assert os.environ["CALKIT_HUB"] == "https://staging.calkit.io"
    assert calkit.config.get_hub() == "staging"
    hub_cli._use_hub("other-calkit.example.edu")
    assert os.environ["CALKIT_HUB"] == "https://other-calkit.example.edu"
    assert calkit.config.get_hub() == "https://other-calkit.example.edu"
    # Without the option, resolution is left to get_hub, so nothing here
    # overrides the project's own declaration
    monkeypatch.delenv("CALKIT_HUB", raising=False)
    with open("calkit.yaml", "w") as f:
        f.write("hub: https://staging.calkit.io\n")
    hub_cli._use_hub(None)
    assert "CALKIT_HUB" not in os.environ
    assert calkit.config.get_hub() == "staging"


def test_cloud_login_already_logged_in(monkeypatch, capsys):
    def _get(path):
        assert path == "/user"
        return {"email": "user@example.com"}

    patch_hub(monkeypatch, get=_get)
    hub_cli.login()
    out = capsys.readouterr().out
    assert "Authenticated successfully" in out


def test_cloud_login_device_flow_success(monkeypatch, capsys):
    call_counts = {"token_polls": 0}
    post_calls = []

    class DummyConfig:
        def __init__(self):
            self.token = None
            self.access_token = None
            self.refresh_token = None
            self.written = False

        def write(self):
            self.written = True

    cfg = DummyConfig()

    def _get(path):
        assert path == "/user"
        raise HTTPError("401: Not authenticated")

    def _post(path, **kwargs):
        post_calls.append((path, kwargs))
        if path == "/login/device":
            return {
                "device_code": "dev-123",
                "verification_uri": (
                    "https://app.example.com/cli-auth?device_code=dev-123"
                ),
                "expires_in": 60,
                "interval": 1,
            }
        if path == "/login/device/token":
            call_counts["token_polls"] += 1
            if call_counts["token_polls"] < 2:
                return {"detail": "Authorization pending"}
            return {
                "access_token": "ckp_test_access",
                "refresh_token": "ckp_test_refresh",
            }
        raise AssertionError(f"Unexpected path: {path}")

    patch_hub(monkeypatch, get=_get, post=_post)
    monkeypatch.setattr(hub_cli.calkit.config, "read", lambda: cfg)
    monkeypatch.setattr(
        hub_cli.calkit.hub.core.webbrowser, "open", lambda _url: True
    )
    monkeypatch.setattr(
        hub_cli.calkit.hub.core.time, "sleep", lambda _seconds: None
    )
    hub_cli.login()
    out = capsys.readouterr().out
    assert "Authorize this device by opening this URL:" in out
    assert "Waiting for authorization" in out
    assert "Logged in successfully" in out
    assert cfg.access_token == "ckp_test_access"
    assert cfg.refresh_token == "ckp_test_refresh"
    assert cfg.token is None  # PAT field must not be touched by device login
    assert cfg.written is True
    assert post_calls[0][0] == "/login/device"
    assert post_calls[0][1].get("auth") is False
    assert post_calls[1][0] == "/login/device/token"
    assert post_calls[1][1].get("auth") is False


def test_cloud_login_force_re_authenticates(monkeypatch, capsys):
    """--force should start the device flow even when already authenticated."""

    class DummyConfig:
        def __init__(self):
            self.token = None
            self.access_token = None
            self.refresh_token = None

        def write(self):
            pass

    cfg = DummyConfig()

    def _get(path):
        return {"email": "user@example.com"}

    def _post(path, **kwargs):
        if path == "/login/device":
            return {
                "device_code": "dev-force",
                "verification_uri": "https://example.com/auth",
                "expires_in": 60,
                "interval": 1,
            }
        if path == "/login/device/token":
            return {
                "access_token": "ckp_new_access",
                "refresh_token": "ckp_new_refresh",
            }
        raise AssertionError(f"Unexpected path: {path}")

    patch_hub(monkeypatch, get=_get, post=_post)
    monkeypatch.setattr(hub_cli.calkit.config, "read", lambda: cfg)
    monkeypatch.setattr(
        hub_cli.calkit.hub.core.webbrowser, "open", lambda _url: True
    )
    monkeypatch.setattr(hub_cli.calkit.hub.core.time, "sleep", lambda _s: None)
    hub_cli.login(force=True)
    out = capsys.readouterr().out
    assert "Logged in successfully" in out
    assert cfg.access_token == "ckp_new_access"


def test_cloud_login_device_code_expired(monkeypatch):
    """Expired device code during polling should raise Exit."""

    def _get(path):
        raise HTTPError("401: Not authenticated")

    def _post(path, **kwargs):
        if path == "/login/device":
            return {
                "device_code": "dev-exp",
                "verification_uri": "https://example.com/auth",
                "expires_in": 60,
                "interval": 1,
            }
        raise Exception("401: Device code has expired")

    patch_hub(monkeypatch, get=_get, post=_post)
    monkeypatch.setattr(
        hub_cli.calkit.hub.core.webbrowser, "open", lambda _url: True
    )
    monkeypatch.setattr(hub_cli.calkit.hub.core.time, "sleep", lambda _s: None)
    with pytest.raises(typer.Exit):
        hub_cli.login()


def test_cloud_login_device_code_not_found(monkeypatch):
    """Not-found device code during polling should raise Exit."""

    def _get(path):
        raise HTTPError("401: Not authenticated")

    def _post(path, **kwargs):
        if path == "/login/device":
            return {
                "device_code": "dev-nf",
                "verification_uri": "https://example.com/auth",
                "expires_in": 60,
                "interval": 1,
            }
        raise Exception("404: Device code not found")

    patch_hub(monkeypatch, get=_get, post=_post)
    monkeypatch.setattr(
        hub_cli.calkit.hub.core.webbrowser, "open", lambda _url: True
    )
    monkeypatch.setattr(hub_cli.calkit.hub.core.time, "sleep", lambda _s: None)
    with pytest.raises(typer.Exit):
        hub_cli.login()


def test_cloud_login_in_ci(monkeypatch, capsys):
    errors: list[Exception] = [ValueError("No token found; set CALKIT_TOKEN")]
    flows = []

    def _get(path):
        if errors:
            raise errors[0]
        return {"email": "user@example.com"}

    def _run_device_flow():
        flows.append(1)
        return "ckp_new"

    patch_hub(monkeypatch, get=_get, run_device_flow=_run_device_flow)
    monkeypatch.setenv("CI", "true")
    monkeypatch.setattr("calkit.core.is_tty", lambda: False)
    # With nobody to authorize a device, the flow isn't started, and the
    # error says why there's no token
    with pytest.raises(typer.Exit):
        hub_cli.login()
    assert "in CI: No token found; set CALKIT_TOKEN" in capsys.readouterr().err
    # A rejected token is named
    errors[:] = [HTTPError("403: Token has expired")]
    with pytest.raises(typer.Exit):
        hub_cli.login()
    assert "in CI: 403: Token has expired" in capsys.readouterr().err
    # Advice to run this command isn't repeated
    errors[:] = [ValueError("No token found; Run 'calkit hub login'")]
    with pytest.raises(typer.Exit):
        hub_cli.login()
    assert "in CI; set CALKIT_TOKEN" in capsys.readouterr().err
    with pytest.raises(typer.Exit):
        hub_cli.login(force=True)
    assert "in CI; set CALKIT_TOKEN" in capsys.readouterr().err
    assert not flows
    # A token that works, e.g., from GitHub OIDC, is all it takes
    errors.clear()
    hub_cli.login()
    assert "Authenticated successfully" in capsys.readouterr().out
    # Including one that only works for a repo's projects
    bound = "Token only works for pulling and pushing projects in o/r"
    errors[:] = [HTTPError(f"403: {bound}")]
    hub_cli.login()
    out = capsys.readouterr().out
    assert "Authenticated successfully" in out
    assert f"\n{bound}\n" in out
    assert not flows
    # Someone at a terminal can still log in, whatever CI is set to
    errors[:] = [ValueError("No token found")]
    monkeypatch.setattr("calkit.core.is_tty", lambda: True)
    hub_cli.login()
    assert flows == [1]
    # As can a caller without one where CI is set to say it isn't
    monkeypatch.setattr("calkit.core.is_tty", lambda: False)
    monkeypatch.setenv("CI", "false")
    hub_cli.login()
    assert flows == [1, 1]


def test_git_credential(monkeypatch):
    from typer.testing import CliRunner

    calls = []

    def get(path, **kwargs):
        calls.append(path)
        if token is None:
            raise ValueError("No token found")
        return {"access_token": token}

    monkeypatch.setattr(calkit.hub, "get", get)

    def ask(operation: str, host: str = "github.com") -> str:
        result = CliRunner().invoke(
            hub_cli.hub_app,
            ["git-credential", operation],
            input=f"protocol=https\nhost={host}\n\n",
        )
        assert result.exit_code == 0
        return result.output

    token: str | None = "ghu_from_hub"
    assert ask("get") == "username=x-access-token\npassword=ghu_from_hub\n"
    # Only GitHub's, and nothing to store or erase
    calls.clear()
    assert ask("get", host="gitlab.com") == ""
    assert ask("store") == "" and ask("erase") == ""
    assert calls == []
    # Without a token, Git is told why and gets nothing
    token = None
    output = ask("get")
    assert "Couldn't get GitHub token from hub" in output
    assert "password=" not in output

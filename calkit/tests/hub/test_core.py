"""Unit tests for calkit.hub token management."""

from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import calkit.hub.core as hub


def test_get_base_url_env_override(monkeypatch):
    monkeypatch.delenv("CALKIT_CLOUD_BASE_URL", raising=False)
    monkeypatch.setenv("CALKIT_HUB_API_BASE_URL", "http://localhost:9999")
    assert hub.get_base_url() == "http://localhost:9999"
    # The old name still works, so existing setups don't break
    monkeypatch.delenv("CALKIT_HUB_API_BASE_URL")
    monkeypatch.setenv("CALKIT_CLOUD_BASE_URL", "http://localhost:8888")
    assert hub.get_base_url() == "http://localhost:8888"
    # ...but the new one wins when both are set
    monkeypatch.setenv("CALKIT_HUB_API_BASE_URL", "http://localhost:9999")
    assert hub.get_base_url() == "http://localhost:9999"


def test_get_base_url_no_override(monkeypatch):
    monkeypatch.delenv("CALKIT_HUB_API_BASE_URL", raising=False)
    monkeypatch.delenv("CALKIT_CLOUD_BASE_URL", raising=False)
    # CALKIT_ENV=test is set by pytest config → should return the test-env URL
    assert hub.get_base_url() == "http://api.localhost"


def test_hub_urls(monkeypatch):
    # CALKIT_ENV=test is set by pytest config → the local dev web app URL
    assert hub.get_hub_url() == "http://localhost:5173"
    monkeypatch.setenv("CALKIT_HUB", "calkit.io")
    assert hub.get_hub_url() == "https://calkit.io"
    # Known hub URLs map back to their environment names, tolerating a
    # trailing slash; arbitrary hubs are not yet resolvable
    assert hub.env_for_hub("https://calkit.io") == "production"
    assert hub.env_for_hub("https://calkit.io/") == "production"
    assert hub.env_for_hub("https://staging.calkit.io") == "staging"
    assert hub.env_for_hub("http://localhost:5173") == "local"
    assert hub.env_for_hub("localhost") == "local"
    assert hub.env_for_hub("http://localhost/") == "local"
    assert hub.env_for_hub("localhost:8080") is None
    monkeypatch.setenv("CALKIT_HUB", "localhost")
    assert hub.get_hub_url() == "http://localhost:5173"
    assert hub.get_base_url() == "http://api.localhost"
    assert hub.env_for_hub("https://other-calkit.io") is None


def test_api_url_from_hub_url(monkeypatch):
    # A hub's API lives on the api subdomain of its host, so its URL is all
    # that's needed to reach it
    assert (
        hub.api_url_from_hub_url("https://calkit.example.edu")
        == "https://api.calkit.example.edu"
    )
    # A missing scheme is filled in, https for a real host
    assert (
        hub.api_url_from_hub_url("calkit.example.edu")
        == "https://api.calkit.example.edu"
    )
    # A trailing slash and a path don't change the host
    assert (
        hub.api_url_from_hub_url("https://calkit.example.edu/")
        == "https://api.calkit.example.edu"
    )
    # A port is carried over, and a local host stays on http
    assert (
        hub.api_url_from_hub_url("http://localhost:8000")
        == "http://api.localhost:8000"
    )
    # A URL that already names the API host is left alone rather than
    # picking up a second prefix
    assert (
        hub.api_url_from_hub_url("https://api.calkit.example.edu")
        == "https://api.calkit.example.edu"
    )
    with pytest.raises(ValueError):
        hub.api_url_from_hub_url("https://")
    # An arbitrary hub resolves through the rule, while the built-in
    # environments keep their explicitly declared URLs
    monkeypatch.delenv("CALKIT_HUB_API_BASE_URL", raising=False)
    monkeypatch.delenv("CALKIT_CLOUD_BASE_URL", raising=False)
    monkeypatch.delenv("CALKIT_ENV", raising=False)
    monkeypatch.setenv("CALKIT_HUB", "https://calkit.example.edu")
    assert hub.get_base_url() == "https://api.calkit.example.edu"
    monkeypatch.setenv("CALKIT_HUB", "calkit.io")
    assert hub.get_base_url() == "https://api.calkit.io"


def _make_jwt(exp: float) -> str:
    """Build a minimal unsigned JWT with the given ``exp`` claim."""
    header = base64.urlsafe_b64encode(
        json.dumps({"alg": "HS256", "typ": "JWT"}).encode()
    ).rstrip(b"=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"sub": "test", "exp": exp}).encode()
    ).rstrip(b"=")
    return f"{header.decode()}.{payload.decode()}.fakesig"


def test_jwt_exp_extracts_claim():
    exp = time.time() + 3600
    token = _make_jwt(exp)
    assert hub._jwt_exp(token) == pytest.approx(exp, abs=1)


def test_jwt_exp_returns_none_for_opaque_token():
    assert hub._jwt_exp("ckp_someopaquesecret") is None


def test_jwt_exp_returns_none_for_malformed():
    # Too many segments — payload is not valid JSON
    assert hub._jwt_exp("not.a.jwt.at.all.with.too.many.parts") is None
    # No dots at all — split(".")[1] raises IndexError, caught → None
    assert hub._jwt_exp("notajwt") is None


def test_token_is_expiring_false_when_far_in_future():
    token = _make_jwt(time.time() + 3600)
    assert hub._token_is_expiring(token) is False


def test_token_is_expiring_true_when_within_buffer():
    token = _make_jwt(time.time() + hub._REFRESH_BUFFER_SECONDS - 1)
    assert hub._token_is_expiring(token) is True


def test_token_is_expiring_false_for_pat():
    # Opaque PATs have no exp claim — should never be considered expiring
    assert hub._token_is_expiring("ckp_someopaquesecret") is False


def test_get_token_returns_cached_pat(monkeypatch):
    base_url = hub.get_base_url()
    monkeypatch.setitem(hub._tokens, base_url, "pat-token")
    assert hub.get_token() == "pat-token"


def test_get_token_proactively_refreshes_expiring_jwt(monkeypatch):
    base_url = hub.get_base_url()
    expiring = _make_jwt(time.time() + 10)  # within buffer
    monkeypatch.setitem(hub._tokens, base_url, expiring)

    class DummyCfg:
        token = None
        access_token = expiring
        refresh_token = "ref-tok"

        def write(self):
            pass

    fresh = _make_jwt(time.time() + 3600)

    def _fake_do_refresh():
        hub._tokens[base_url] = fresh
        return fresh

    monkeypatch.setattr(hub, "_do_refresh", _fake_do_refresh)
    monkeypatch.setattr(hub.config, "read", lambda: DummyCfg())
    assert hub.get_token() == fresh


def test_get_token_falls_back_to_pat_in_config(monkeypatch):
    base_url = hub.get_base_url()
    monkeypatch.setitem(hub._tokens, base_url, None)
    # Ensure the None entry is actually absent so the cache miss path runs
    del hub._tokens[base_url]

    class DummyCfg:
        token = "my-pat"
        access_token = None
        refresh_token = None

        def write(self):
            pass

    monkeypatch.setattr(hub.config, "read", lambda: DummyCfg())
    assert hub.get_token() == "my-pat"
    assert hub._tokens[base_url] == "my-pat"


def test_get_token_raises_when_no_credentials(monkeypatch):
    base_url = hub.get_base_url()
    hub._tokens.pop(base_url, None)

    class DummyCfg:
        token = None
        access_token = None
        refresh_token = None

        def write(self):
            pass

    monkeypatch.setattr(hub.config, "read", lambda: DummyCfg())
    # The suite also runs in GitHub Actions, where the advice differs
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL", raising=False)
    with pytest.raises(ValueError, match="calkit hub login"):
        hub.get_token()


def test_get_token_from_github_oidc(monkeypatch, caplog):
    base_url = hub.get_base_url()
    hub._tokens.pop(base_url, None)
    monkeypatch.setattr(hub, "_github_oidc_failures", {})

    class DummyCfg:
        token: str | None = None
        access_token: str | None = None
        refresh_token = None

        def write(self):
            pass

    class DummyResp:
        def __init__(self, status_code: int, data: dict):
            self.status_code = status_code
            self.ok = status_code < 400
            self.reason = "Refused"
            self._data = data

        def raise_for_status(self):
            if not self.ok:
                raise hub.HTTPError(f"{self.status_code}")

        def json(self):
            return self._data

    calls = []
    hub_resps: list[DummyResp] = []

    def _get(url, **kwargs):
        calls.append(("get", url, kwargs))
        return DummyResp(200, {"value": "oidc-jwt"})

    def _post(url, **kwargs):
        calls.append(("post", url, kwargs))
        return hub_resps.pop(0)

    cfg = DummyCfg()
    monkeypatch.setattr(hub.config, "read", lambda: cfg)
    monkeypatch.setattr(hub.requests, "get", _get)
    monkeypatch.setattr(hub.requests, "post", _post)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL", raising=False)
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", raising=False)
    # A workflow without the permission is told about it, and nothing is
    # asked of GitHub or the hub
    with pytest.raises(ValueError, match="No token found.*id-token: write"):
        hub.get_token()
    assert not calls
    # With it, any step of the job is logged in, as GitHub says who runs it
    request_url = "https://actions.example.com/idtoken?api-version=2.0"
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", request_url)
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "request-token")
    first = _make_jwt(time.time() + 3600)
    hub_resps.append(DummyResp(200, {"access_token": first}))
    assert hub.get_token() == first
    assert calls[0][:2] == ("get", request_url)
    assert calls[0][2]["params"] == {"audience": "localhost"}
    assert calls[0][2]["headers"] == {"Authorization": "Bearer request-token"}
    assert calls[1][1] == base_url + "/login/github-oidc"
    assert calls[1][2]["headers"] == {"Authorization": "Bearer oidc-jwt"}
    # It's kept for the rest of the process
    assert hub.get_token() == first
    assert len(calls) == 2
    # Once it expires, e.g., in a long run, another replaces it
    monkeypatch.setitem(hub._tokens, base_url, _make_jwt(time.time() + 10))
    second = _make_jwt(time.time() + 3600)
    hub_resps.append(DummyResp(200, {"access_token": second}))
    assert hub.get_token() == second
    # So is an expired token passed in, e.g., the run action's own
    hub._tokens.pop(base_url)
    cfg.token = _make_jwt(time.time() - 10)
    third = _make_jwt(time.time() + 3600)
    hub_resps.append(DummyResp(200, {"access_token": third}))
    with caplog.at_level("WARNING", logger=hub.logger.name):
        assert hub.get_token() == third
    assert "Hub token has expired" in caplog.text
    # A token that hasn't expired is used as is, even about to, since the
    # login may be someone else's, as is anyone's login
    hub._tokens.pop(base_url)
    cfg.token = _make_jwt(time.time() + 10)
    assert hub.get_token() == cfg.token
    hub._tokens.pop(base_url)
    cfg.token = "ckp_opaque"
    assert hub.get_token() == "ckp_opaque"
    hub._tokens.pop(base_url)
    cfg.token = None
    cfg.access_token = _make_jwt(time.time() + 3600)
    assert hub.get_token() == cfg.access_token
    assert len(calls) == 6
    # The hub's refusal is reported, and not asked for again right away
    hub._tokens.pop(base_url)
    cfg.access_token = None
    hub_resps.append(DummyResp(404, {"detail": "No user for octocat"}))
    with pytest.raises(ValueError, match="OIDC login failed: 404: No user"):
        hub.get_token()
    assert len(calls) == 8
    with pytest.raises(ValueError, match="OIDC login failed: 404: No user"):
        hub.get_token()
    assert len(calls) == 8
    # An expired token is still used when it can't be replaced
    cfg.token = _make_jwt(time.time() - 10)
    assert hub.get_token() == cfg.token
    # It's tried again later
    hub._tokens.pop(base_url)
    cfg.token = None
    monkeypatch.setitem(hub._github_oidc_failures, base_url, (0.0, "old"))
    hub_resps.append(DummyResp(200, {"access_token": first}))
    assert hub.get_token() == first
    assert base_url not in hub._github_oidc_failures
    hub._tokens.pop(base_url)
    # Nothing is sent to a URL that could be read as two hosts, one of them
    # the audience's, nor in the clear
    n_calls = len(calls)
    for url in [
        r"https://evil.example\@api.calkit.io",
        "https://user:pw@api.calkit.io",
        "https://api.calkit.io/path",
        "http://api.calkit.io",
    ]:
        monkeypatch.setenv("CALKIT_HUB_API_BASE_URL", url)
        with pytest.raises(ValueError, match="No token found"):
            hub.get_token()
    assert len(calls) == n_calls
    # A hub is asked as itself
    monkeypatch.setenv("CALKIT_HUB_API_BASE_URL", "https://api.calkit.io/")
    hub_resps.append(DummyResp(200, {"access_token": first}))
    assert hub.get_token() == first
    assert calls[-2][2]["params"] == {"audience": "calkit.io"}
    assert calls[-1][1] == "https://api.calkit.io/login/github-oidc"
    hub._tokens.pop("https://api.calkit.io/")


def test_do_refresh_returns_new_token(monkeypatch):
    base_url = hub.get_base_url()

    class DummyCfg:
        refresh_token = "old-refresh"
        access_token = "old-access"

        def write(self):
            pass

    fresh = _make_jwt(time.time() + 3600)

    class DummyResp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"access_token": fresh, "refresh_token": "new-refresh"}

    monkeypatch.setattr(hub.config, "read", lambda: DummyCfg())
    monkeypatch.setattr(hub.requests, "post", lambda *_a, **_kw: DummyResp())
    with hub._refresh_lock:
        result = hub._do_refresh()
    assert result == fresh
    assert hub._tokens[base_url] == fresh


def test_do_refresh_returns_none_on_http_error(monkeypatch):
    class DummyCfg:
        refresh_token = "old-refresh"
        access_token = "old-access"

        def write(self):
            pass

    class FailResp:
        status_code = 401

        def raise_for_status(self):
            raise Exception("401 Unauthorized")

        def json(self):
            return {}

    monkeypatch.setattr(hub.config, "read", lambda: DummyCfg())
    monkeypatch.setattr(hub.requests, "post", lambda *_a, **_kw: FailResp())
    with hub._refresh_lock:
        result = hub._do_refresh()
    assert result is None


def test_do_refresh_returns_none_when_no_refresh_token(monkeypatch):
    class DummyCfg:
        refresh_token = None
        access_token = None

        def write(self):
            pass

    monkeypatch.setattr(hub.config, "read", lambda: DummyCfg())
    with hub._refresh_lock:
        result = hub._do_refresh()
    assert result is None


def test_request_retries_on_401_with_refresh(monkeypatch):
    base_url = hub.get_base_url()
    fresh = _make_jwt(time.time() + 3600)
    call_count = {"n": 0}

    class Resp401:
        status_code = 401

        def raise_for_status(self):
            from requests.exceptions import HTTPError

            raise HTTPError("401")

        def json(self):
            return {"detail": "Unauthorized"}

    class Resp200:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    def _fake_get(url, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return Resp401()
        return Resp200()

    monkeypatch.setattr(hub._session, "get", _fake_get)
    monkeypatch.setitem(hub._tokens, base_url, fresh)
    monkeypatch.setattr(hub, "_try_refresh", lambda: fresh)
    result = hub._request("get", "/test", base_url=base_url)
    assert result == {"ok": True}
    assert call_count["n"] == 2


def test_request_invalid_credentials_403_triggers_refresh(monkeypatch):
    """A 403 whose detail says credentials are invalid should be treated
    like a 401 — refresh attempted, request retried."""
    base_url = hub.get_base_url()
    fresh = _make_jwt(time.time() + 3600)
    call_count = {"n": 0}

    class Resp403:
        status_code = 403

        def raise_for_status(self):
            from requests.exceptions import HTTPError

            raise HTTPError("403")

        def json(self):
            return {"detail": "Could not validate credentials"}

    class Resp200:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    def _fake_get(url, **kwargs):
        call_count["n"] += 1
        return Resp403() if call_count["n"] == 1 else Resp200()

    monkeypatch.setattr(hub._session, "get", _fake_get)
    monkeypatch.setitem(hub._tokens, base_url, fresh)
    monkeypatch.setattr(hub, "_try_refresh", lambda: fresh)
    result = hub._request("get", "/test", base_url=base_url)
    assert result == {"ok": True}
    assert call_count["n"] == 2


def test_request_replaces_expired_pat_through_github_oidc(monkeypatch, caplog):
    base_url = hub.get_base_url()
    fresh = _make_jwt(time.time() + 3600)
    sent: list[str] = []
    details = ["Token has expired"]
    oidc_logins = []

    class Resp:
        def __init__(self, status_code: int, data: dict):
            self.status_code = status_code
            self._data = data

        def raise_for_status(self):
            if self.status_code >= 400:
                raise hub.HTTPError(str(self.status_code))

        def json(self):
            return self._data

    def _fake_get(url, headers=None, **kwargs):
        sent.append(headers["Authorization"])
        if headers["Authorization"] == f"Bearer {fresh}":
            return Resp(200, {"ok": True})
        return Resp(403, {"detail": details[0]})

    def _fake_oidc(url):
        oidc_logins.append(url)
        if not os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"):
            return None
        hub._tokens[url] = fresh
        return fresh

    monkeypatch.setattr(hub._session, "get", _fake_get)
    monkeypatch.setattr(hub, "_try_refresh", lambda: None)
    monkeypatch.setattr(hub, "_token_from_github_oidc", _fake_oidc)
    monkeypatch.setattr(hub, "is_interactive_login_allowed", lambda _: False)
    # An expired PAT, e.g., an old CI secret, is replaced by the job's login
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://gh.example")
    monkeypatch.setitem(hub._tokens, base_url, "ckp_expired")
    with caplog.at_level("WARNING", logger=hub.logger.name):
        assert hub._request("get", "/test", base_url=base_url) == {"ok": True}
    assert sent == ["Bearer ckp_expired", f"Bearer {fresh}"]
    assert oidc_logins == [base_url]
    assert "Hub token has expired" in caplog.text
    # A token another thread already replaced is used without logging in
    sent.clear()
    oidc_logins.clear()
    monkeypatch.setitem(hub._tokens, base_url, "ckp_expired")
    real_get_headers = hub.get_headers

    def _get_headers_then_replace(headers=None, auth=True):
        result = real_get_headers(headers, auth=auth)
        hub._tokens[base_url] = fresh
        return result

    monkeypatch.setattr(hub, "get_headers", _get_headers_then_replace)
    assert hub._request("get", "/test", base_url=base_url) == {"ok": True}
    assert oidc_logins == []
    monkeypatch.setattr(hub, "get_headers", real_get_headers)
    # Without GitHub to vouch for the run, the hub's refusal is raised, once
    sent.clear()
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL")
    monkeypatch.setitem(hub._tokens, base_url, "ckp_expired")
    with pytest.raises(hub.HTTPError, match="403: Token has expired"):
        hub._request("get", "/test", base_url=base_url)
    assert sent == ["Bearer ckp_expired"]
    assert oidc_logins == [base_url]
    # A token that's invalid rather than expired isn't replaced
    oidc_logins.clear()
    details[0] = "Invalid token"
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://gh.example")
    with pytest.raises(hub.HTTPError, match="403: Invalid token"):
        hub._request("get", "/test", base_url=base_url)
    assert oidc_logins == []
    # Nor is one refused by another endpoint, which would be sent the hub's
    # new token, or with no attempt left to use it
    details[0] = "Token has expired"
    for kwargs in [
        {"base_url": "https://other.example"},
        {"base_url": base_url, "max_retries": 0},
    ]:
        with pytest.raises(hub.HTTPError, match="403: Token has expired"):
            hub._request("get", "/test", **kwargs)
    assert oidc_logins == []


def test_request_permission_403_does_not_trigger_refresh(monkeypatch):
    """A 403 that's a real permission denial (e.g. user not allowed to
    create a project under an org) must surface as an HTTPError, not
    silently trigger refresh/device login."""
    base_url = hub.get_base_url()
    fresh = _make_jwt(time.time() + 3600)
    call_count = {"n": 0}
    refresh_calls = {"n": 0}

    class Resp403Perm:
        status_code = 403

        def raise_for_status(self):
            from requests.exceptions import HTTPError

            raise HTTPError("403")

        def json(self):
            return {"detail": "You are not allowed to create projects here"}

    def _fake_post(url, **kwargs):
        call_count["n"] += 1
        return Resp403Perm()

    def _fake_refresh():
        refresh_calls["n"] += 1
        return fresh

    monkeypatch.setattr(hub._session, "post", _fake_post)
    monkeypatch.setitem(hub._tokens, base_url, fresh)
    monkeypatch.setattr(hub, "_try_refresh", _fake_refresh)
    with pytest.raises(Exception):
        hub._request("post", "/projects", base_url=base_url)
    assert call_count["n"] == 1
    assert refresh_calls["n"] == 0


def test_request_retries_on_transient_5xx(monkeypatch):
    """Transient 5xx responses are retried with backoff; a persistent 5xx
    eventually exhausts retries and surfaces as an HTTPError."""
    from requests.exceptions import HTTPError

    base_url = hub.get_base_url()
    fresh = _make_jwt(time.time() + 3600)
    monkeypatch.setitem(hub._tokens, base_url, fresh)
    # Avoid real sleeping during backoff.
    monkeypatch.setattr(hub.time, "sleep", lambda *_a, **_kw: None)

    class Resp:
        def __init__(self, status_code):
            self.status_code = status_code

        def raise_for_status(self):
            if self.status_code >= 400:
                raise HTTPError(f"{self.status_code}")

        def json(self):
            return {"ok": True} if self.status_code < 400 else {}

    # Case 1: each transient 5xx status is retried once, then succeeds.
    for transient_status in (500, 502, 503, 504):
        statuses = [transient_status, 200]
        calls = {"n": 0}

        def _fake_get(url, **kwargs):
            status = statuses[calls["n"]]
            calls["n"] += 1
            return Resp(status)

        monkeypatch.setattr(hub._session, "get", _fake_get)
        result = hub._request("get", "/test", base_url=base_url)
        assert result == {"ok": True}
        assert calls["n"] == 2
    # Case 2: a persistent 500 exhausts all retries and raises HTTPError.
    persistent = {"n": 0}

    def _fake_get_500(url, **kwargs):
        persistent["n"] += 1
        return Resp(500)

    monkeypatch.setattr(hub._session, "get", _fake_get_500)
    with pytest.raises(HTTPError):
        hub._request("get", "/test", base_url=base_url)
    # Initial attempt plus max_retries follow-ups.
    assert persistent["n"] == 11


def test_request_retries_on_network_error(monkeypatch):
    """Transient network errors (read/connect timeout, connection reset) are
    retried; a persistent one eventually propagates."""
    from requests.exceptions import ConnectionError as ReqConnErr
    from requests.exceptions import Timeout

    base_url = hub.get_base_url()
    fresh = _make_jwt(time.time() + 3600)
    monkeypatch.setitem(hub._tokens, base_url, fresh)
    monkeypatch.setattr(hub.time, "sleep", lambda *_a, **_kw: None)

    class Resp200:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    # Case 1: two transient network errors, then success.
    errors = [Timeout("read timeout"), ReqConnErr("connection reset")]
    calls = {"n": 0}

    def _fake_get(url, **kwargs):
        calls["n"] += 1
        if calls["n"] <= len(errors):
            raise errors[calls["n"] - 1]
        return Resp200()

    monkeypatch.setattr(hub._session, "get", _fake_get)
    assert hub._request("get", "/test", base_url=base_url) == {"ok": True}
    assert calls["n"] == 3
    # Case 2: a persistent network error exhausts retries and propagates.
    persistent = {"n": 0}

    def _always_timeout(url, **kwargs):
        persistent["n"] += 1
        raise Timeout("read timeout")

    monkeypatch.setattr(hub._session, "get", _always_timeout)
    with pytest.raises(Timeout):
        hub._request("get", "/test", base_url=base_url)
    assert persistent["n"] == 11


def test_concurrent_refresh_fires_only_once(monkeypatch):
    """Many threads calling get_token() on an expiring JWT should trigger
    exactly one refresh request, not one per thread."""
    base_url = hub.get_base_url()
    expiring = _make_jwt(time.time() + 10)
    hub._tokens[base_url] = expiring
    refresh_call_count = {"n": 0}
    fresh = _make_jwt(time.time() + 3600)

    def _fake_do_refresh():
        refresh_call_count["n"] += 1
        time.sleep(0.02)  # simulate network latency
        hub._tokens[base_url] = fresh
        return fresh

    class DummyCfg:
        token = None
        access_token = expiring
        refresh_token = "ref"

        def write(self):
            pass

    monkeypatch.setattr(hub, "_do_refresh", _fake_do_refresh)
    monkeypatch.setattr(hub.config, "read", lambda: DummyCfg())
    results = []

    def _worker():
        results.append(hub.get_token())

    threads = [threading.Thread(target=_worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert refresh_call_count["n"] == 1
    assert all(r == fresh for r in results)


def test_request_can_skip_retries_and_login(monkeypatch):
    # A background report is worth making but not worth waiting on, so a
    # caller can turn off both the backoff and the login prompt
    attempts = {"n": 0}

    class _Resp:
        status_code = 503

        def json(self):
            return {"detail": "unavailable"}

        def raise_for_status(self):
            raise hub.HTTPError("503")

    def fake_post(*a, **k):
        attempts["n"] += 1
        return _Resp()

    monkeypatch.setattr(hub._session, "post", fake_post)
    monkeypatch.setattr(hub, "get_headers", lambda h, auth=True: {})
    monkeypatch.setattr(hub, "get_base_url", lambda: "http://x")
    with pytest.raises(hub.HTTPError):
        hub.post("/p", max_retries=0)
    # One attempt, not eleven: a transient 5xx is not retried when asked not
    # to, so the caller isn't held up by a hub that's down
    assert attempts["n"] == 1

    # And with no token, allow_login=False raises rather than prompting
    def no_token(h, auth=True):
        raise ValueError("No token found")

    monkeypatch.setattr(hub, "get_headers", no_token)
    prompted = {"n": 0}
    monkeypatch.setattr(
        hub,
        "run_device_flow",
        lambda: prompted.__setitem__("n", prompted["n"] + 1),
    )
    with pytest.raises(ValueError):
        hub.post("/p", max_retries=0, allow_login=False)
    assert prompted["n"] == 0


@pytest.mark.skipif(
    sys.platform == "win32", reason="Credential channels are POSIX only"
)
def test_tokens_from_hub_link(monkeypatch, tmp_path):
    import os
    import shutil
    import socket
    import tempfile

    # A hub link answering a session's requests, in a short path, since
    # sockets' are limited
    sock_dir = tempfile.mkdtemp(dir="/tmp")
    path = os.path.join(sock_dir, "s")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(8)
    seen: list[dict] = []
    refusal: dict[str, str] = {}

    def serve() -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                req = json.loads(conn.makefile().readline())
                seen.append(req)
                if req.get("secret") != "s3cret":
                    reply: dict = {"error": "Not this session's secret"}
                elif refusal:
                    reply = refusal
                else:
                    reply = {"token": _make_jwt(time.time() + 900 + len(seen))}
                conn.sendall((json.dumps(reply) + "\n").encode())

    threading.Thread(target=serve, daemon=True).start()
    try:
        monkeypatch.setenv("CALKIT_HUB_API_BASE_URL", "https://api.hub.test")
        base_url = hub.get_base_url()
        monkeypatch.delitem(hub._tokens, base_url, raising=False)

        def no_config():
            raise AssertionError("The config isn't for the link's hub")

        monkeypatch.setattr(hub.config, "read", no_config)
        assert not hub.uses_link(base_url)
        monkeypatch.setenv(hub.LINK_SOCKET_ENV, path)
        monkeypatch.setenv(hub.LINK_SECRET_ENV, "s3cret")
        monkeypatch.setenv(hub.LINK_API_URL_ENV, base_url + "/")
        assert hub.uses_link(base_url)
        assert not hub.uses_link("https://api.other.test")
        # In a link's session, the link's hub's tokens come from the link,
        # once each until they're about to expire
        first = hub.get_token()
        assert hub.get_token() == first
        assert seen == [
            {
                "type": "hub.token",
                "api_url": base_url,
                "fresh": False,
                "secret": "s3cret",
            }
        ]
        hub._tokens[base_url] = _make_jwt(time.time() + 10)
        assert hub.get_token() != first
        assert len(seen) == 2

        # One the hub refuses is replaced with a fresh one, without a login
        class Resp:
            def __init__(self, status: int, body: dict) -> None:
                self.status_code = status
                self.body = body

            def raise_for_status(self) -> None:
                if self.status_code >= 400:
                    from requests.exceptions import HTTPError

                    raise HTTPError(str(self.status_code))

            def json(self) -> dict:
                return self.body

        responses = [Resp(403, {"detail": "Invalid token"}), Resp(200, {})]
        monkeypatch.setattr(
            hub._session, "get", lambda url, **kw: responses.pop(0)
        )

        def no_login():
            raise AssertionError("No device login")

        tty = SimpleNamespace(isatty=lambda: True)
        monkeypatch.setattr(hub, "run_device_flow", no_login)
        monkeypatch.setattr(hub, "sys", SimpleNamespace(stdin=tty, stdout=tty))
        assert hub._request("get", "/user") == {}
        assert seen[-1]["fresh"] is True
        # The link's refusal is what's said, rather than starting a login
        refusal["error"] = "The sign-in ended"
        hub._tokens.pop(base_url)
        with pytest.raises(hub.LinkCredentialError, match="sign-in ended"):
            hub._request("get", "/user")
        # Nor does it answer without the session's secret
        refusal.clear()
        monkeypatch.setenv(hub.LINK_SECRET_ENV, "wrong")
        with pytest.raises(hub.LinkCredentialError, match="secret"):
            hub.get_token()
        # Nor once it's gone
        monkeypatch.setenv(hub.LINK_SOCKET_ENV, path + "-gone")
        with pytest.raises(hub.LinkCredentialError, match="Couldn't reach"):
            hub.get_token()

        # Other hubs' come from the config as usual
        class DummyCfg:
            token = "my-pat"

        monkeypatch.setenv("CALKIT_HUB_API_BASE_URL", "https://api.other.test")
        monkeypatch.delitem(hub._tokens, hub.get_base_url(), raising=False)
        monkeypatch.setattr(hub.config, "read", lambda: DummyCfg())
        assert hub.get_token() == "my-pat"
    finally:
        server.close()
        shutil.rmtree(sock_dir, ignore_errors=True)


def test_get_project_name(tmp_dir):
    files = {
        "calkit.yaml": "owner: o\nname: top\nsubprojects:\n  - path: paper\n",
        "paper/calkit.yaml": "name: Paper\nsubprojects:\n  - path: ./figs/\n",
        "paper/figs/calkit.yaml": "title: No name of its own\n",
        "examples/demo/calkit.yaml": "owner: o\nname: demo\n",
    }
    for fpath, text in files.items():
        os.makedirs(os.path.dirname(fpath) or ".", exist_ok=True)
        with open(fpath, "w") as f:
            f.write(text)
    # A project nobody lists is on the hub by its own name, even in a
    # folder of another project
    assert hub.get_project_name() == "o/top"
    assert hub.get_project_name("examples/demo") == "o/demo"
    # Subprojects are named under their superprojects, by their own name,
    # or their folder's without one
    assert hub.get_project_name("paper") == "o/top~paper"
    assert hub.get_project_name("paper/figs") == "o/top~paper~figs"
    # Whichever project above lists it, not only the nearest
    os.makedirs("mid/sub")
    for fpath in ["mid/calkit.yaml", "mid/sub/calkit.yaml"]:
        with open(fpath, "w") as f:
            f.write(f"owner: o\nname: {os.path.dirname(fpath)[-3:]}\n")
    with open("calkit.yaml", "a") as f:
        f.write("  - path: mid/sub\n  - path:\n")
    assert hub.get_project_name("mid/sub") == "o/top~sub"
    # A Git submodule is a repo of its own, so it's never nested, even when
    # listed as a subproject
    import git

    git.Repo.init(".")
    os.makedirs("code")
    with open("code/calkit.yaml", "w") as f:
        f.write("owner: o2\nname: code\n")
    git.Repo.init("code")
    with open("calkit.yaml", "a") as f:
        f.write("  - path: code\n")
    assert hub.get_project_name("code") == "o2/code"
    assert hub.get_project_name("paper") == "o/top~paper"

"""Tests for the ``invenio`` module."""

import os
import re

import pytest
import requests

import calkit


def test_get_base_url(monkeypatch):
    monkeypatch.delenv("CALKIT_USE_PROD_FOR_TESTS", raising=False)
    get_base_url = calkit.invenio.get_base_url
    # The test environment uses each service's instance for testing
    assert get_base_url("zenodo") == "https://sandbox.zenodo.org/api"
    assert get_base_url("caltechdata") == "https://data.caltechlibrary.dev/api"
    # A caller that knows better, e.g., the hub, says which
    assert calkit.invenio.get_site_url("zenodo", production=True) == (
        "https://zenodo.org"
    )
    assert calkit.invenio.get_site_url("caltechdata", production=False) == (
        "https://data.caltechlibrary.dev"
    )
    # Forcing production, or pointing at another server, wins
    monkeypatch.setenv("CALKIT_USE_PROD_FOR_TESTS", "1")
    assert get_base_url("zenodo") == "https://zenodo.org/api"
    assert get_base_url("caltechdata") == "https://data.caltech.edu/api"
    monkeypatch.setenv("CALKIT_INVENIO_BASE_URL_CALTECHDATA", "http://x/api")
    assert get_base_url("caltechdata") == "http://x/api"
    monkeypatch.delenv("CALKIT_INVENIO_BASE_URL_CALTECHDATA")
    monkeypatch.delenv("CALKIT_USE_PROD_FOR_TESTS")
    for env in ["staging", "production"]:
        monkeypatch.setattr(calkit.config, "get_env", lambda: env)
        assert get_base_url("caltechdata") == "https://data.caltech.edu/api"
        assert get_base_url("zenodo") == "https://zenodo.org/api"
    with pytest.raises(ValueError, match="Unknown archival service"):
        get_base_url("nope")  # type: ignore[arg-type]


def test_get_token(monkeypatch):
    from requests.exceptions import HTTPError

    class MockConfig:
        zenodo_token = None
        caltechdata_token = None

    class MockResponse:
        def __init__(self, status_code):
            self.status_code = status_code

        def raise_for_status(self):
            pass

    paths = []
    result: list = [{"access_token": "from-hub"}]

    def get_from_hub(path, **kwargs):
        paths.append(path)
        if isinstance(result[0], Exception):
            raise result[0]
        return result[0]

    with monkeypatch.context() as m:
        m.setattr(calkit.config, "read", lambda: MockConfig())
        m.setattr(calkit.hub, "get", get_from_hub)
        m.setattr(calkit.hub, "get_hub_url", lambda: "https://hub.example")
        m.delenv("ZENODO_TOKEN", raising=False)
        m.delenv("CALTECHDATA_TOKEN", raising=False)
        m.delenv("CALKIT_INVENIO_BASE_URL_CALTECHDATA", raising=False)
        m.delenv("CALKIT_USE_PROD_FOR_TESTS", raising=False)
        get_token_and_base_url = calkit.invenio.get_token_and_base_url
        test_url = "https://data.caltechlibrary.dev/api"
        # With no token on this machine, the hub is asked for the connected
        # account's, and an older hub doesn't say which instance it's on
        assert calkit.invenio.get_token("zenodo") == "from-hub"
        assert get_token_and_base_url("caltechdata") == ("from-hub", test_url)
        assert paths == ["/user/zenodo-token", "/user/caltechdata-token"]
        # The hub's token only works on the instance the hub says it's for
        hub_url = "https://data.caltech.edu/api"
        result[0] = {"access_token": "from-hub", "base_url": hub_url}
        assert get_token_and_base_url("caltechdata") == ("from-hub", hub_url)
        sent = []

        def get_from_service(url, **kwargs):
            sent.append((url, kwargs["params"]))
            return MockResponse(200)

        m.setattr(requests, "get", get_from_service)
        calkit.invenio.get("/records", service="caltechdata", as_json=False)
        calkit.invenio.get(
            "/records", service="caltechdata", as_json=False, auth=False
        )
        assert sent == [
            (f"{hub_url}/records", {"access_token": "from-hub"}),
            (f"{test_url}/records", {}),
        ]
        # Unless every request is pointed at another server
        m.setenv("CALKIT_INVENIO_BASE_URL_CALTECHDATA", "http://x/api")
        assert get_token_and_base_url("caltechdata") == (
            "from-hub",
            "http://x/api",
        )
        m.delenv("CALKIT_INVENIO_BASE_URL_CALTECHDATA")
        # A token in the config comes before the hub's, for the instance
        # this machine would use, as does Zenodo's in its older variable,
        # which CaltechDATA has no like of
        paths.clear()
        m.setenv("ZENODO_TOKEN", "from-env")
        m.setenv("CALTECHDATA_TOKEN", "from-env")
        assert calkit.invenio.get_token("zenodo") == "from-env"
        assert get_token_and_base_url("caltechdata") == ("from-hub", hub_url)
        m.setattr(MockConfig, "caltechdata_token", "from-config")
        assert get_token_and_base_url("caltechdata") == (
            "from-config",
            test_url,
        )
        assert paths == ["/user/caltechdata-token"]
        m.setattr(MockConfig, "caltechdata_token", None)
        m.delenv("ZENODO_TOKEN")
        m.delenv("CALTECHDATA_TOKEN")
        # An account that isn't connected says where to connect it
        settings_url = "https://hub.example/settings?tab=connected-accounts"
        not_connected = (
            f"No CaltechDATA token; connect CaltechDATA at {settings_url} "
            "or set one with 'calkit config set caltechdata_token'"
        )
        for status_code in [401, 409]:
            calkit.invenio._hub_refusals.clear()
            result[0] = HTTPError(
                f"{status_code}: no", response=MockResponse(status_code)
            )
            with pytest.raises(ValueError) as e:
                calkit.invenio.get_token("caltechdata")
            assert str(e.value) == not_connected
        # The hub isn't asked again for a while, e.g., for each release
        # being listed, though it is for another service
        paths.clear()
        result[0] = {"access_token": "from-hub"}
        with pytest.raises(ValueError) as e:
            calkit.invenio.get_token("caltechdata")
        assert str(e.value) == not_connected
        assert calkit.invenio.get_token("zenodo") == "from-hub"
        assert paths == ["/user/zenodo-token"]
        m.setattr(calkit.invenio, "HUB_REFUSAL_SECONDS", 0)
        assert calkit.invenio.get_token("caltechdata") == "from-hub"
        # In a terminal, a command that needs the token opens the hub's page
        # to connect the account and waits for it, without logging in again
        opened = []
        answers = [
            HTTPError("409: no", response=MockResponse(409)),
            HTTPError("409: no", response=MockResponse(409)),
            {"access_token": "connected"},
        ]
        asked = []

        def get_when_connected(path, **kwargs):
            asked.append(kwargs)
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        with m.context() as m2:
            m2.setattr(calkit.hub, "get", get_when_connected)
            m2.setattr(calkit.invenio.time, "sleep", lambda seconds: None)
            m2.setattr("webbrowser.open", opened.append)
            m2.setattr("sys.stdin.isatty", lambda: True)
            m2.setattr("sys.stdout.isatty", lambda: True)
            m2.delenv("CALKIT_NO_INTERACTIVE_LOGIN", raising=False)
            m2.setattr(
                calkit.hub, "is_interactive_login_allowed", lambda: True
            )
            assert (
                calkit.invenio.get_token("caltechdata", connect=True)
                == "connected"
            )
            assert opened == [settings_url]
            assert asked == [
                {},
                {"allow_login": False},
                {"allow_login": False},
            ]
            # Not with nobody at the terminal, nor unless asked to
            opened.clear()
            answers[:] = [HTTPError("409: no", response=MockResponse(409))] * 2
            with pytest.raises(ValueError):
                calkit.invenio.get_token("caltechdata")
            m2.setattr("sys.stdin.isatty", lambda: False)
            with pytest.raises(ValueError):
                calkit.invenio.get_token("caltechdata", connect=True)
            assert not opened
            # Giving up after a while says where to connect it
            m2.setattr("sys.stdin.isatty", lambda: True)
            m2.setattr(calkit.invenio, "ACCOUNT_CONNECT_WAIT_SECONDS", 0)
            answers[:] = [HTTPError("409: no", response=MockResponse(409))]
            with pytest.raises(ValueError) as e:
                calkit.invenio.get_token("caltechdata", connect=True)
            assert str(e.value) == not_connected
            assert opened == [settings_url]
        # An older hub has no route for it, and one without an OAuth client
        # can't connect it either
        for status_code in [404, 501]:
            calkit.invenio._hub_refusals.clear()
            result[0] = HTTPError(
                f"{status_code}: no", response=MockResponse(status_code)
            )
            with pytest.raises(ValueError) as e:
                calkit.invenio.get_token("caltechdata")
            assert str(e.value) == (
                "No CaltechDATA token, and https://hub.example can't connect "
                "CaltechDATA; set one with "
                "'calkit config set caltechdata_token'"
            )
        # A hub link's session can't ask for it
        calkit.invenio._hub_refusals.clear()
        result[0] = HTTPError("403: no", response=MockResponse(403))
        with pytest.raises(ValueError) as e:
            calkit.invenio.get_token("caltechdata")
        assert str(e.value) == (
            "No CaltechDATA token, and https://hub.example won't give one "
            "here; set one with 'calkit config set caltechdata_token'"
        )
        # Not being logged in to the hub says so too
        result[0] = ValueError("No token found; Run 'calkit hub login'")
        with pytest.raises(ValueError) as e:
            calkit.invenio.get_token("zenodo")
        assert str(e.value).startswith(
            f"No Zenodo token; connect Zenodo at {settings_url} or set one"
        )
        assert str(e.value).endswith(
            "(No token found; Run 'calkit hub login')"
        )
        # Anything else from the hub is passed on
        calkit.invenio._hub_refusals.clear()
        result[0] = HTTPError("500: boom", response=MockResponse(500))
        with pytest.raises(HTTPError, match="500: boom"):
            calkit.invenio.get_token("caltechdata")
        with pytest.raises(ValueError, match="Unknown archival service"):
            calkit.invenio.get_token("nope")  # type: ignore[arg-type]
    calkit.invenio._hub_refusals.clear()
    # CI sets a token, and a maintainer may run a local hub to ask for one;
    # anyone else has neither
    try:
        token = calkit.invenio.get_token("zenodo")
    except requests.ConnectionError:
        pytest.skip("No Zenodo token, and no local hub to fetch one from")
    except ValueError as e:
        if not str(e).startswith("No Zenodo token"):
            raise
        pytest.skip("No Zenodo token, and no hub token to fetch one with")
    assert isinstance(token, str)


def test_extract_doi():
    extract_doi = calkit.invenio.extract_doi
    # DOI under pids (e.g. publish response or reserved draft)
    assert (
        extract_doi({"pids": {"doi": {"identifier": "10.5281/zenodo.1"}}})
        == "10.5281/zenodo.1"
    )
    # DOI at the top level
    assert extract_doi({"doi": "10.5281/zenodo.2"}) == "10.5281/zenodo.2"
    # DOI under metadata
    assert (
        extract_doi({"metadata": {"doi": "10.5281/zenodo.3"}})
        == "10.5281/zenodo.3"
    )
    # Empty pids (publish response without a reserved DOI) returns None
    assert extract_doi({"pids": {}}) is None
    assert extract_doi({"pids": {"doi": {}}}) is None
    assert extract_doi({}) is None


def test_request_retries(monkeypatch):
    import requests
    from requests.exceptions import HTTPError

    class MockResponse:
        def __init__(self, status_code):
            self.status_code = status_code
            self.text = "boom"

        def json(self):
            return {"message": "boom"}

        def raise_for_status(self):
            pass

    monkeypatch.setattr(calkit.invenio.time, "sleep", lambda seconds: None)
    calls = []

    def make_func(responses):
        def func(url, **kwargs):
            calls.append(kwargs.get("timeout"))
            result = responses[min(len(calls) - 1, len(responses) - 1)]
            if isinstance(result, Exception):
                raise result
            return MockResponse(result)

        return func

    # A gateway timeout on an idempotent request is retried until it works,
    # and every attempt carries a timeout so nothing can hang forever
    monkeypatch.setattr(requests, "put", make_func([504, 504, 200]))
    calkit.invenio.put("/x", auth=False, as_json=False)
    assert len(calls) == 3
    assert all(t == calkit.invenio.get_timeout() for t in calls)
    # Connection errors are retried the same way
    calls.clear()
    monkeypatch.setattr(
        requests, "get", make_func([requests.ConnectionError(), 200])
    )
    calkit.invenio.get("/x", auth=False, as_json=False)
    assert len(calls) == 2
    # Retries eventually give up rather than looping forever
    calls.clear()
    monkeypatch.setattr(requests, "get", make_func([503]))
    try:
        calkit.invenio.get("/x", auth=False, as_json=False)
        raise AssertionError("Expected an HTTPError")
    except HTTPError:
        pass
    assert len(calls) == calkit.invenio.MAX_ATTEMPTS
    # A POST isn't retried, since the far end may have acted on it, and the
    # error says so
    calls.clear()
    monkeypatch.setattr(requests, "post", make_func([504]))
    try:
        calkit.invenio.post("/x", auth=False, as_json=False)
        raise AssertionError("Expected an HTTPError")
    except HTTPError as e:
        assert "not retried automatically" in str(e)
    assert len(calls) == 1
    # An explicit timeout from the caller is left alone
    calls.clear()
    monkeypatch.setattr(requests, "get", make_func([200]))
    calkit.invenio.get("/x", auth=False, as_json=False, timeout=5)
    assert calls == [5]


def test_get_timeout(monkeypatch):
    assert calkit.invenio.get_timeout() == (
        calkit.invenio.CONNECT_TIMEOUT,
        calkit.invenio.READ_TIMEOUT,
    )
    monkeypatch.setenv("CALKIT_INVENIO_TIMEOUT", "12")
    assert calkit.invenio.get_timeout() == (
        calkit.invenio.CONNECT_TIMEOUT,
        12.0,
    )


def _mock_service(monkeypatch, httpserver):
    monkeypatch.setenv(
        "CALKIT_INVENIO_BASE_URL_ZENODO", httpserver.url_for("").rstrip("/")
    )
    monkeypatch.setenv("ZENODO_TOKEN", "test-token")
    monkeypatch.setattr(calkit.invenio.time, "sleep", lambda seconds: None)
    # Small parts so a small file still goes up in several of them
    monkeypatch.setattr(calkit.invenio, "MULTIPART_PART_SIZE", 1024)


def test_upload_file_multipart(tmp_path, monkeypatch, httpserver):
    import json

    from werkzeug import Response

    _mock_service(monkeypatch, httpserver)
    content = os.urandom(2500)
    fpath = tmp_path / "archive.zip"
    fpath.write_bytes(content)
    received = {}
    commits = []

    def init(request):
        entry = json.loads(request.data)[0]
        transfer = entry["transfer"]
        assert transfer["type"] == "M"
        assert transfer["parts"] == 3
        assert entry["size"] == 2500
        parts = [
            {"part": n, "url": httpserver.url_for(f"/s3/part{n}")}
            for n in range(1, transfer["parts"] + 1)
        ]
        return Response(
            json.dumps(
                {
                    "entries": [
                        {"key": "README.md", "transfer": {"type": "L"}},
                        {
                            "key": entry["key"],
                            "transfer": transfer,
                            "links": {"parts": parts},
                        },
                    ]
                }
            ),
            content_type="application/json",
        )

    failed_once = []

    def part(request):
        n = int(request.path.removeprefix("/s3/part"))
        # Storage hiccups on one part, which is sent again
        if n == 2 and not failed_once:
            failed_once.append(n)
            return Response("busy", status=503)
        # The part URL is presigned, so it carries no API token
        assert "access_token" not in request.args
        received[n] = request.data
        return Response("", status=200)

    def commit(request):
        commits.append(request.path)
        return Response("{}", content_type="application/json")

    httpserver.expect_request(
        "/records/abc/draft/files", method="POST"
    ).respond_with_handler(init)
    httpserver.expect_request(
        re.compile(r"^/s3/part\d+$"), method="PUT"
    ).respond_with_handler(part)
    httpserver.expect_request(
        "/records/abc/draft/files/archive.zip/commit", method="POST"
    ).respond_with_handler(commit)
    progress = []
    calkit.invenio.upload_file(
        "abc", str(fpath), progress=lambda done, total: progress.append(done)
    )
    assert b"".join(received[n] for n in sorted(received)) == content
    assert [len(received[n]) for n in sorted(received)] == [1024, 1024, 452]
    assert commits == ["/records/abc/draft/files/archive.zip/commit"]
    assert progress == [0, 1024, 2048, 2500]


def test_upload_file_single(tmp_path, monkeypatch, httpserver):
    import json

    from werkzeug import Response

    _mock_service(monkeypatch, httpserver)
    content = os.urandom(2500)
    fpath = tmp_path / "archive.zip"
    fpath.write_bytes(content)
    inits = []
    bodies = []

    def init(request):
        entry = json.loads(request.data)[0]
        inits.append(entry)
        # A server without multipart support refuses the transfer type
        if "transfer" in entry:
            return Response(
                json.dumps({"message": "Invalid transfer type"}),
                status=400,
                content_type="application/json",
            )
        return Response('{"entries": []}', content_type="application/json")

    def content_put(request):
        bodies.append(request.get_data())
        # A gateway timeout the first time means the whole file goes again
        if len(bodies) == 1:
            return Response("", status=504)
        return Response("", status=200)

    httpserver.expect_request(
        "/records/abc/draft/files", method="POST"
    ).respond_with_handler(init)
    httpserver.expect_request(
        "/records/abc/draft/files/archive.zip/content", method="PUT"
    ).respond_with_handler(content_put)
    httpserver.expect_request(
        "/records/abc/draft/files/archive.zip/commit", method="POST"
    ).respond_with_json({})
    progress = []
    calkit.invenio.upload_file(
        "abc", str(fpath), progress=lambda done, total: progress.append(done)
    )
    assert [("transfer" in e) for e in inits] == [True, False]
    assert bodies == [content, content]
    assert progress[-1] == 2500


def test_get_part_size(monkeypatch):
    mib = 1024 * 1024
    part = calkit.invenio.MULTIPART_PART_SIZE
    assert calkit.invenio.get_part_size(10 * mib) == part
    # A file too big for the part limit at the default size gets bigger parts
    huge = part * calkit.invenio.MULTIPART_MAX_PARTS * 3
    size = calkit.invenio.get_part_size(huge)
    assert size % mib == 0
    assert -(-huge // size) <= calkit.invenio.MULTIPART_MAX_PARTS

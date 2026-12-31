"""Tests for ``calkit.office_link``."""

import base64
import http.client
import json
import os
import plistlib
import shutil
import ssl
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import calkit
import calkit.export
import calkit.git
import calkit.office_link
from calkit.office_link import get_reply
from calkit.tests.test_browser_link import git, make_home, make_project

MANIFEST = """<?xml version="1.0" encoding="UTF-8"?>
<OfficeApp xmlns="http://schemas.microsoft.com/office/appforoffice/1.1">
  <Id>0b3c4d5e-0000-5000-8000-000000000001</Id>
</OfficeApp>
"""


def test_get_allowed_origins(monkeypatch):
    from calkit.office_link import get_allowed_origins

    monkeypatch.setattr(
        "calkit.hub.get_hub_url", lambda: "https://Hub.Example.edu/"
    )
    monkeypatch.setenv(
        "CALKIT_OFFICE_ORIGINS",
        "https://a.example.com, ,https://b.org:8443/,http://c.org",
    )
    origins = get_allowed_origins()
    assert origins == {
        "https://localhost:3000",
        "https://calkit.io",
        "https://hub.example.edu",
        "https://a.example.com",
        "https://b.org:8443",
    }
    # Hubs not in use, and pages not over HTTPS, which Office won't load
    # add-ins from, aren't answered
    monkeypatch.setattr("calkit.hub.get_hub_url", lambda: "http://localhost")
    monkeypatch.delenv("CALKIT_OFFICE_ORIGINS")
    assert get_allowed_origins() == {
        "https://localhost:3000",
        "https://calkit.io",
    }


def test_refused_requests(monkeypatch):
    monkeypatch.setattr(
        "calkit.browser_link.get_reply",
        lambda msg: {"id": msg.get("id"), "ok": True, "result": None},
    )
    assert get_reply({"id": 1, "type": "job.start", "kind": "run"})["ok"]
    assert get_reply({"id": 2, "type": "project.status"})["ok"]
    # Only the browser link's requests and jobs the add-in uses are answered
    for msg in [
        {"id": 3, "type": "job.start", "kind": "clone"},
        {"id": 4, "type": "job.start"},
        {"id": 5, "type": "overleaf.saveSession"},
        {"id": 6, "type": "folder.choose"},
    ]:
        reply = get_reply(msg)
        assert reply["id"] == msg["id"] and not reply["ok"], msg


def test_status_and_upgrade(tmp_path, monkeypatch):
    import socket

    from calkit.office_link import (
        ca_trusted,
        get_own_cert_paths,
        get_status,
        make_certs,
        serve,
    )

    make_home(tmp_path, monkeypatch)
    make_certs()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    installed = calkit.__version__
    monkeypatch.setattr(calkit.office_link, "UPGRADE_CHECK_SECONDS", 0.05)
    monkeypatch.setattr(
        "calkit.hub.link.get_installed_version", lambda: installed
    )
    result = {}
    thread = threading.Thread(
        target=lambda: result.update(upgraded=serve(port)), daemon=True
    )
    thread.start()
    for _ in range(100):
        status = get_status(port)
        if status["version"] is not None:
            break
        time.sleep(0.05)
    assert status == {
        "cert_path": get_own_cert_paths()["localhost_crt"],
        "addin_path": None,
        "login_path": None,
        "version": calkit.__version__,
        "error": None,
    }
    # Calkit upgraded under it stops it, so the new version can start
    installed = "999.0.0"
    thread.join(timeout=10)
    assert result == {"upgraded": True}
    status = get_status(port)
    assert status["version"] is None
    assert status["error"].startswith("Link not running")
    # Whether the CA is trusted already, where Calkit can tell
    calls = []
    returncode = 0

    def run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode)

    monkeypatch.setattr("subprocess.run", run)
    ca_path = get_own_cert_paths()["ca_crt"]
    monkeypatch.setattr(sys, "platform", "darwin")
    assert ca_trusted(ca_path) is True
    assert calls[-1] == ["security", "verify-cert", "-c", ca_path]
    monkeypatch.setattr(sys, "platform", "win32")
    returncode = 1
    assert ca_trusted(ca_path) is False
    assert calls[-1][:4] == ["certutil", "-user", "-verifystore", "Root"]
    monkeypatch.setattr(sys, "platform", "linux")
    assert ca_trusted(ca_path) is None


def test_certs(tmp_path, monkeypatch):
    from cryptography import x509

    from calkit.office_link import (
        get_cert_paths,
        get_own_cert_paths,
        make_certs,
        read_cert_expiry,
    )

    home = make_home(tmp_path, monkeypatch)
    # None until one's made or the add-in's dev setup made one
    assert get_cert_paths() is None
    paths = make_certs()
    assert get_cert_paths() == (
        paths["localhost_crt"],
        paths["localhost_key"],
    )
    if os.name != "nt":
        assert os.stat(paths["ca_key"]).st_mode & 0o777 == 0o600
        assert os.stat(paths["localhost_key"]).st_mode & 0o777 == 0o600
    with open(paths["localhost_crt"], "rb") as f:
        cert = x509.load_pem_x509_certificate(f.read())
    with open(paths["ca_crt"], "rb") as f:
        ca_bytes = f.read()
    ca = x509.load_pem_x509_certificate(ca_bytes)
    assert cert.issuer == ca.subject
    assert cert.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value.get_values_for_type(x509.DNSName) == ["localhost"]
    # Short enough for Apple, and issued again from the same CA when
    # close to expiring
    assert read_cert_expiry(paths["localhost_crt"]) - datetime.now(
        timezone.utc
    ) < timedelta(days=398)
    monkeypatch.setattr(calkit.office_link, "CERT_RENEW_DAYS", 1000)
    get_cert_paths()
    with open(paths["localhost_crt"], "rb") as f:
        renewed = x509.load_pem_x509_certificate(f.read())
    assert renewed.serial_number != cert.serial_number
    with open(paths["ca_crt"], "rb") as f:
        assert f.read() == ca_bytes
    monkeypatch.setattr(calkit.office_link, "CERT_RENEW_DAYS", 30)
    # The add-in's dev certificate is used if there's none of Calkit's,
    # unless it's expired
    dev_dir = home / ".office-addin-dev-certs"
    dev_dir.mkdir()
    shutil.copy(paths["localhost_crt"], dev_dir / "localhost.crt")
    shutil.copy(paths["localhost_key"], dev_dir / "localhost.key")
    shutil.rmtree(os.path.dirname(get_own_cert_paths()["ca_crt"]))
    assert get_cert_paths() == (
        str(dev_dir / "localhost.crt"),
        str(dev_dir / "localhost.key"),
    )
    monkeypatch.setattr(
        calkit.office_link,
        "read_cert_expiry",
        lambda path: datetime.now(timezone.utc) - timedelta(days=1),
    )
    assert get_cert_paths() is None


def test_trust_cmds(tmp_path, monkeypatch):
    from calkit.office_link import (
        get_linux_trust_text,
        get_trust_cmds,
        get_untrust_cmds,
        make_certs,
    )

    home = make_home(tmp_path, monkeypatch)
    ca_path = make_certs()["ca_crt"]
    keychain = str(home / "Library" / "Keychains" / "login.keychain-db")
    monkeypatch.setattr(sys, "platform", "darwin")
    assert get_trust_cmds(ca_path) == [
        ["security", "add-trusted-cert", "-r", "trustRoot", "-k"]
        + [keychain, ca_path]
    ]
    untrust = get_untrust_cmds(ca_path)
    assert untrust[0] == ["security", "remove-trusted-cert", ca_path]
    assert untrust[1][:3] == ["security", "delete-certificate", "-Z"]
    assert len(untrust[1][3]) == 40 and untrust[1][4] == keychain
    monkeypatch.setattr(sys, "platform", "win32")
    assert get_trust_cmds(ca_path) == [
        ["certutil", "-user", "-addstore", "Root", ca_path]
    ]
    assert get_untrust_cmds(ca_path)[0][:4] == [
        "certutil",
        "-user",
        "-delstore",
        "Root",
    ]
    # Calkit can't on Linux, so it says how
    monkeypatch.setattr(sys, "platform", "linux")
    assert get_trust_cmds(ca_path) == [] == get_untrust_cmds(ca_path)
    assert ca_path in get_linux_trust_text(ca_path)


def post(port, body, origin="https://localhost:3000", ca_path=None):
    context = ssl.create_default_context(cafile=ca_path)
    conn = http.client.HTTPSConnection(
        "localhost", port, context=context, timeout=60
    )
    headers = {"Content-Type": "application/json"}
    if origin is not None:
        headers["Origin"] = origin
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    conn.request("POST", "/", body=data, headers=headers)
    resp = conn.getresponse()
    text = resp.read()
    conn.close()
    return resp, json.loads(text) if text else None


def test_server(tmp_path, monkeypatch):
    from calkit.office_link import make_certs, make_server

    make_home(tmp_path, monkeypatch)
    paths = make_certs()
    ca_path = paths["ca_crt"]
    server = make_server(
        0,
        origins={"https://localhost:3000"},
        cert_paths=(paths["localhost_crt"], paths["localhost_key"]),
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # A preflight from an allowed origin, which WebView2 asks for
        # private network access in
        context = ssl.create_default_context(cafile=ca_path)
        conn = http.client.HTTPSConnection("localhost", port, context=context)
        conn.request(
            "OPTIONS",
            "/",
            headers={
                "Origin": "https://localhost:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
                "Access-Control-Request-Private-Network": "true",
            },
        )
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 204
        assert resp.getheader("Access-Control-Allow-Origin") == (
            "https://localhost:3000"
        )
        assert resp.getheader("Access-Control-Allow-Headers") == (
            "content-type"
        )
        assert resp.getheader("Access-Control-Allow-Private-Network") == (
            "true"
        )
        # Any other origin, or none, gets nothing a page could read
        conn.request(
            "OPTIONS", "/", headers={"Origin": "https://evil.example.com"}
        )
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 403
        assert resp.getheader("Access-Control-Allow-Origin") is None
        conn.close()
        for origin in ["https://evil.example.com", "null", None]:
            resp, body = post(
                port, {"id": 1, "type": "ping"}, origin=origin, ca_path=ca_path
            )
            assert resp.status == 403 and body is None
            assert resp.getheader("Access-Control-Allow-Origin") is None
        # An unknown request is refused, as the browser link refuses one
        resp, body = post(port, {"id": 7, "type": "nope"}, ca_path=ca_path)
        assert resp.status == 200
        assert resp.getheader("Access-Control-Allow-Origin") == (
            "https://localhost:3000"
        )
        assert body == {
            "id": 7,
            "ok": False,
            "error": "Unknown request type 'nope'",
        }
        resp, body = post(
            port,
            {"id": "a", "type": "office.deck", "url": "https://x.org/d.pptx"},
            ca_path=ca_path,
        )
        assert body == {"id": "a", "ok": True, "result": {"local": False}}
        # What it can't read
        resp, body = post(port, b"[1]", ca_path=ca_path)
        assert resp.status == 400 and "JSON object" in body["error"]
        resp, body = post(port, b"{", ca_path=ca_path)
        assert resp.status == 400 and not body["ok"]
        # One too big is refused before it's sent
        conn = http.client.HTTPSConnection("localhost", port, context=context)
        conn.putrequest("POST", "/")
        conn.putheader("Origin", "https://localhost:3000")
        conn.putheader(
            "Content-Length", str(calkit.office_link.MAX_REQUEST_BYTES + 1)
        )
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status == 413 and not json.loads(resp.read())["ok"]
        conn.close()
        # Requests that change things take turns, but others don't wait
        active = {"n": 0, "max": 0}
        lock = threading.Lock()
        all_active = threading.Event()

        def get_slow_reply(msg):
            with lock:
                active["n"] += 1
                active["max"] = max(active["max"], active["n"])
                if active["n"] == 3:
                    all_active.set()
            # Long enough for others to start if they may, however slowly
            # they connect
            all_active.wait(0.3 if msg["type"] == "project.status" else 30)
            with lock:
                active["n"] -= 1
            return {"id": msg.get("id"), "ok": True, "result": None}

        monkeypatch.setattr("calkit.browser_link.get_reply", get_slow_reply)
        for kind, expected_max in [("project.status", 1), ("job.get", 3)]:
            active["max"] = 0
            threads = [
                threading.Thread(
                    target=post,
                    args=(port, {"id": i, "type": kind}),
                    kwargs={"ca_path": ca_path},
                )
                for i in range(3)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            assert active["max"] == expected_max, kind
    finally:
        server.shutdown()
        server.server_close()


def test_get_deck(tmp_path, monkeypatch):
    from calkit.browser_link import get_checkout_paths
    from calkit.office_link import get_deck

    home = make_home(tmp_path, monkeypatch)
    main = home / "calkit" / "proj"
    make_project(main, "me", "proj")
    (main / "slides").mkdir()
    (main / "slides" / "talk deck.pptx").write_bytes(b"pptx")
    (main / "calkit.yaml").write_text(
        "owner: me\nname: proj\n"
        "presentations:\n  - path: slides/talk deck.pptx\n"
        "pipeline:\n  stages:\n"
        "    export-talk:\n      kind: pptx-export\n"
        "      source_path: slides/talk deck.pptx\n"
        "      outputs: [slides/talk deck.pdf]\n"
        "    other:\n      kind: pptx-export\n"
        "      source_path: slides/other.pptx\n"
        "      outputs: [slides/other.pdf]\n"
    )
    git("add", "-A", cwd=main)
    git("commit", "-q", "-m", "Init", cwd=main)
    # A worktree elsewhere, e.g., in a folder that isn't searched
    worktree = tmp_path / "elsewhere" / "proj-wt"
    os.makedirs(worktree.parent)
    git("worktree", "add", "-q", str(worktree), cwd=main)
    main_path = os.path.realpath(main)
    wt_path = os.path.realpath(worktree)
    assert get_checkout_paths("me", "proj") == [main_path]
    deck_path = str(worktree / "slides" / "talk deck.pptx")
    expected = {
        "local": True,
        "path": os.path.abspath(deck_path),
        "root": wt_path,
        "rel_path": "slides/talk deck.pptx",
        "project": "me/proj",
        "export_stages": ["export-talk"],
        "in_presentations": True,
        "hub_url": None,
    }
    assert get_deck(deck_path) == expected
    # It's the checkout used for the project from now on
    assert get_checkout_paths("me", "proj") == [wt_path, main_path]
    reply = get_reply({"type": "checkouts.get", "project": "me/proj"})
    assert reply["result"]["path"] == wt_path
    # Given as a file URL, as a Mac or Windows may
    assert get_deck(Path(deck_path).as_uri()) == expected
    assert get_checkout_paths("me", "proj")[0] == wt_path
    # One whose DVC storage is on the hub has a page there
    monkeypatch.setattr("calkit.hub.get_base_url", lambda: "https://api.x.io")
    monkeypatch.setattr("calkit.hub.get_hub_url", lambda: "https://x.io/")
    monkeypatch.setattr(
        "calkit.dvc.get_remotes",
        lambda wdir=None: {"calkit": "https://api.x.io/projects/me/proj/dvc"},
    )
    reply = get_reply({"id": 3, "type": "office.deck", "url": deck_path})
    assert reply == {
        "id": 3,
        "ok": True,
        "result": expected | {"hub_url": "https://x.io/me/proj"},
    }
    # One in no project, or not on this machine
    (tmp_path / "loose.pptx").write_bytes(b"pptx")
    loose = get_deck(str(tmp_path / "loose.pptx"))
    assert loose["local"] and loose["root"] is None
    assert loose["project"] is None and loose["export_stages"] == []
    for url in [
        "https://x.sharepoint.com/d.pptx",
        "HTTPS://onedrive.live.com/x",
    ]:
        assert get_deck(url) == {"local": False}
    for url, error in [
        ("", "not saved"),
        (None, "not saved"),
        ("relative/deck.pptx", "Can't find deck"),
        (str(tmp_path / "gone.pptx"), "isn't on this machine"),
    ]:
        with pytest.raises(ValueError, match=error):
            get_deck(url)


def test_read_file(tmp_path, monkeypatch):
    from calkit.office_link import read_file
    from calkit.presentations import get_file_source

    project = tmp_path / "proj"
    make_project(project, "me", "proj")
    (project / "figures").mkdir()
    (project / "figures" / "plot.png").write_bytes(b"png")
    (project / "data.csv.dvc").write_text("outs:\n- path: data.csv\n")
    (project / "dvc.lock").write_text(
        "schema: '2.0'\nstages:\n  make:\n    cmd: make\n    outs:\n"
        "    - path: results\n      md5: abc.dir\n"
    )
    (tmp_path / "secret.txt").write_text("secret")
    if os.name != "nt":
        os.symlink(tmp_path / "secret.txt", project / "link.txt")
    assert read_file(str(project), "figures/plot.png") == {
        "content": base64.b64encode(b"png").decode(),
        "size": 3,
    }
    monkeypatch.setattr(
        "calkit.browser_link.get_checkout_paths",
        lambda owner, name: [str(project)],
    )
    reply = get_reply(
        {
            "type": "office.readFile",
            "project": "me/proj",
            "path": "calkit.yaml",
        }
    )
    assert base64.b64decode(reply["result"]["content"]).startswith(b"owner")
    # As is what to record about one, to tell its version by
    request = {"type": "office.source", "project": "me/proj"}
    reply = get_reply(request | {"path": "calkit.yaml"})
    assert reply["result"] == get_file_source("calkit.yaml", str(project))
    assert not get_reply(request | {"path": "../secret.txt"})["ok"]
    # And whether a deck's project is this one under another name, by a
    # commit it's from
    request = {
        "type": "office.isFromProject",
        "project": "me/proj",
        "linked": "calkit://calkit.io/me/old",
    }
    git("add", "calkit.yaml", cwd=project)
    git("commit", "-qm", "Add", cwd=project)
    commit = calkit.git.get_repo(str(project)).head.commit.hexsha
    for linked, sources, from_project in [
        ("calkit://calkit.io/me/proj", [], True),
        ("calkit://calkit.io/me/old", None, False),
        ("calkit://calkit.io/me/old", [{"commit": "1" * 40}, 1], False),
        ("calkit://calkit.io/me/old", [{"commit": commit}], True),
    ]:
        reply = get_reply(request | {"linked": linked, "sources": sources})
        assert reply["result"] == {"from_project": from_project}
    assert not get_reply(request | {"linked": 1})["ok"]
    for path, error in [
        ("../secret.txt", "isn't in the project"),
        (str(tmp_path / "secret.txt"), "isn't in the project"),
        (".git/config", "Can't read"),
        ("figures", "is a folder"),
        ("data.csv", "stored with DVC"),
        ("results/x.json", "stored with DVC"),
        ("gone.txt", "isn't in the project"),
        (None, "path is required"),
    ] + ([("link.txt", "isn't in the project")] if os.name != "nt" else []):
        with pytest.raises(ValueError, match=error):
            read_file(str(project), path)
    monkeypatch.setattr(calkit.office_link, "MAX_FILE_BYTES", 2)
    with pytest.raises(ValueError, match="is over"):
        read_file(str(project), "figures/plot.png")


def test_projects_request(tmp_path, monkeypatch):
    from calkit.office_link import get_reply

    home = make_home(tmp_path, monkeypatch)
    make_project(home / "calkit" / "proj", "me", "proj")
    # Which a link couldn't name
    make_project(home / "calkit" / "mine", "me", "mine")
    (home / "calkit" / "mine" / "calkit.yaml").write_text("name: mine\n")
    reply = get_reply({"id": 1, "type": "office.projects"})
    assert reply["ok"]
    found = reply["result"]["projects"]
    assert [(p["owner"], p["name"], p["hub"]) for p in found] == [
        ("me", "proj", "calkit.io")
    ]


def test_find_deck_links(tmp_path, monkeypatch):
    from calkit.tests.test_pptx_links import make_linkable_project, strip_links

    deck = make_linkable_project(tmp_path / "proj")
    strip_links(deck)
    monkeypatch.setattr(
        "calkit.browser_link.get_checkout_paths",
        lambda owner, name: [str(tmp_path / "proj")],
    )
    monkeypatch.setattr(
        "calkit.office_link.get_checkout_path",
        lambda project: str(tmp_path / "proj"),
    )
    content = base64.b64encode(deck.read_bytes()).decode()
    reply = get_reply(
        {
            "type": "office.findComponents",
            "project": "me/proj",
            "content": content,
        }
    )
    assert reply["ok"], reply
    found = reply["result"]["suggestions"]
    assert [(s["slide"], s["shape"], s["kind"]) for s in found] == [
        (1, "Picture 1", "figure"),
        (1, "TextBox 2", "value"),
        (1, "TextBox 4", "value"),
        (2, "Table 1", "table"),
    ]
    assert found[2]["text"] == "+1.33" and found[2]["start"] == 6
    for bad, error in [(None, "is required"), ("%%%", "isn't base64")]:
        reply = get_reply(
            {
                "type": "office.findComponents",
                "project": "me/proj",
                "content": bad,
            }
        )
        assert not reply["ok"] and error in reply["error"]


def test_add_deck_export_stage_and_presentation(tmp_path, monkeypatch):
    for var in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{var}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{var}_EMAIL", "test@example.com")
    monkeypatch.setattr(
        calkit.export.Exporter,
        "find_executable",
        lambda self: "/bin/soffice" if self.name == "libreoffice" else None,
    )
    project = tmp_path / "project"
    (project / "slides").mkdir(parents=True)
    subprocess.check_call(["calkit", "init"], cwd=project)
    repo = calkit.git.get_repo(str(project))
    repo.git.config("user.email", "test@example.com")
    repo.git.config("user.name", "Test")
    (project / "slides" / "Talk.pptx").write_bytes(b"pptx")
    (project / "notes.txt").write_text("unsaved")
    monkeypatch.setattr(
        "calkit.browser_link.get_checkout_paths",
        lambda owner, name: [str(project)],
    )
    # A PDF of every slide, beside the deck, which is committed with it
    reply = get_reply(
        {
            "id": 1,
            "type": "office.addExportStage",
            "project": "me/project",
            "path": "slides/Talk.pptx",
        }
    )
    assert reply["ok"], reply
    result = reply["result"]
    assert result["name"] == "export-talk" and result["saved"]
    assert result["output"] == "slides/Talk.pdf"
    assert result["stage"]["kind"] == "pptx-export"
    assert result["stage"]["source_path"] == "slides/Talk.pptx"
    assert result["stage"]["outputs"] == ["slides/Talk.pdf"]
    ck_info = calkit.load_calkit_info(wdir=str(project))
    assert ck_info["pipeline"]["stages"]["export-talk"]["outputs"] == [
        "slides/Talk.pdf"
    ]
    committed = repo.git.show("--name-only", "--format=", "HEAD").split()
    assert {"calkit.yaml", "dvc.yaml", "slides/Talk.pptx.dvc"} <= set(
        committed
    )
    assert "slides/Talk.pptx" not in committed
    assert repo.git.status("--porcelain") == "?? notes.txt"
    # Once only, and only for a deck
    for path, error in [
        ("slides/Talk.pptx", "Stage 'export-talk' already exports"),
        ("notes.txt", "isn't a PowerPoint file"),
        ("../x.pptx", "isn't in the project"),
    ]:
        reply = get_reply(
            {
                "type": "office.addExportStage",
                "project": "me/project",
                "path": path,
            }
        )
        assert not reply["ok"] and error in reply["error"], reply
    # Listed as a presentation, once
    reply = get_reply(
        {
            "type": "office.addPresentation",
            "project": "me/project",
            "path": "slides/Talk.pptx",
            "title": " Talk ",
        }
    )
    assert reply["result"] == {
        "path": "slides/Talk.pptx",
        "kind": "slides",
        "title": "Talk",
    }
    ck_info = calkit.load_calkit_info(wdir=str(project))
    assert ck_info["presentations"] == [reply["result"]]
    committed = repo.git.show("--name-only", "--format=", "HEAD").split()
    assert committed == ["calkit.yaml"]
    assert repo.head.commit.message.strip() == (
        "Add presentation slides/Talk.pptx"
    )
    for msg, error in [
        ({"path": "slides/Talk.pptx"}, "already a presentation"),
        ({"path": "slides/gone.pptx"}, "isn't in the project"),
        ({"path": "slides/Talk.pptx", "title": 3}, "title must be"),
    ]:
        reply = get_reply(
            {"type": "office.addPresentation", "project": "me/project"} | msg
        )
        assert not reply["ok"] and error in reply["error"], reply
    # Without a title
    (project / "slides" / "Other.pptx").write_bytes(b"pptx")
    reply = get_reply(
        {
            "type": "office.addPresentation",
            "project": "me/project",
            "path": "slides/Other.pptx",
        }
    )
    assert reply["result"] == {"path": "slides/Other.pptx", "kind": "slides"}
    # A project that isn't here
    monkeypatch.setattr(
        "calkit.browser_link.get_checkout_paths", lambda owner, name: []
    )
    reply = get_reply(
        {"type": "office.addPresentation", "project": "me/gone", "path": "x"}
    )
    assert reply["error"] == "me/gone isn't on this machine"


def test_sideload(tmp_path, monkeypatch):
    from calkit.office_link import (
        get_manifest_path,
        get_sideload_path,
        read_manifest,
        sideload,
        unsideload,
    )

    home = make_home(tmp_path, monkeypatch)
    manifest_id = "0b3c4d5e-0000-5000-8000-000000000001"
    source = tmp_path / "manifest.xml"
    source.write_text(MANIFEST)
    assert read_manifest(str(source)) == (manifest_id, MANIFEST)
    bad = tmp_path / "bad.xml"
    for text in ["<nope", "<OfficeApp/>"]:
        bad.write_text(text)
        with pytest.raises(ValueError, match="isn't an add-in manifest"):
            read_manifest(str(bad))
    # Or from a URL, e.g., the hub's
    monkeypatch.setattr(
        "requests.get",
        lambda url, timeout: type(
            "Resp", (), {"text": MANIFEST, "raise_for_status": lambda s: None}
        )(),
    )
    assert read_manifest("https://calkit.io/office/manifest.xml")[0] == (
        manifest_id
    )
    # On macOS, in PowerPoint's folder for them
    monkeypatch.setattr(sys, "platform", "darwin")
    path = sideload(str(source))
    assert path == get_sideload_path(manifest_id)
    # Normalized since the folder is written with slashes, as on macOS
    assert os.path.normpath(path).startswith(
        str(home / "Library" / "Containers" / "com.microsoft.Powerpoint")
    )
    assert open(path).read() == MANIFEST
    unsideload()
    assert not os.path.exists(path)
    assert not os.path.exists(get_manifest_path())
    # On Windows, in Office's developer key, pointing to a copy kept here
    registered = {}

    def set_developer_manifest(manifest_id, path):
        registered[manifest_id] = path

    monkeypatch.setattr(
        calkit.office_link, "set_developer_manifest", set_developer_manifest
    )
    monkeypatch.setattr(sys, "platform", "win32")
    assert sideload(str(source)) == get_manifest_path()
    assert registered == {manifest_id: get_manifest_path()}
    unsideload()
    assert registered == {manifest_id: None}
    # Nowhere on Linux
    monkeypatch.setattr(sys, "platform", "linux")
    assert sideload(str(source)) is None
    unsideload()
    unsideload()


def test_start_at_login(tmp_path, monkeypatch):
    from calkit.office_link import (
        LAUNCH_AGENT_LABEL,
        get_launch_agent_path,
        get_startup_script_path,
        get_startup_script_text,
        start_at_login,
        stop,
        stop_at_login,
    )

    make_home(tmp_path, monkeypatch)
    calls = []
    returncode = 0

    def run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, "", "failed")

    monkeypatch.setattr("subprocess.run", run)
    monkeypatch.setattr(
        "subprocess.Popen", lambda cmd, **kw: calls.append(cmd)
    )
    monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
    terminated = []

    class Proc:
        def __init__(self, pid, cmdline):
            self.info = {"pid": pid, "cmdline": cmdline}

        def terminate(self):
            terminated.append(self.info["pid"])

    procs = [
        Proc(1, ["python", "-P", "-m", "calkit.office_link"]),
        Proc(
            2, ["python", "-m", "pytest", "calkit/tests/test_office_link.py"]
        ),
        Proc(os.getpid(), ["python", "-m", "calkit.office_link"]),
        Proc(4, ["python", "-c", "runpy.run_module('calkit.office_link')"]),
    ]
    monkeypatch.setattr("psutil.process_iter", lambda attrs: procs)
    assert stop() == [1, 4] and terminated == [1, 4]
    # A LaunchAgent on macOS, replacing one loaded before
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("CALKIT_OFFICE_ORIGINS", "https://hub.example.edu")
    path = start_at_login()
    assert path == get_launch_agent_path()
    with open(path, "rb") as f:
        plist = plistlib.load(f)
    assert plist["Label"] == LAUNCH_AGENT_LABEL
    assert plist["ProgramArguments"][-2:] == ["-m", "calkit.office_link"]
    assert plist["RunAtLoad"] and plist["KeepAlive"] == {
        "SuccessfulExit": False
    }
    assert plist["EnvironmentVariables"] == {
        "CALKIT_OFFICE_ORIGINS": "https://hub.example.edu"
    }
    assert calls[-2:] == [
        ["launchctl", "bootout", f"gui/501/{LAUNCH_AGENT_LABEL}"],
        ["launchctl", "bootstrap", "gui/501", path],
    ]
    returncode = 1
    with pytest.raises(ValueError, match="failed"):
        start_at_login()
    returncode = 0
    stop_at_login()
    assert calls[-1] == [
        "launchctl",
        "bootout",
        f"gui/501/{LAUNCH_AGENT_LABEL}",
    ]
    assert not os.path.exists(path)
    # A script in the Startup folder on Windows, run now too
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    path = start_at_login()
    assert path == get_startup_script_path()
    assert "Startup" in path and calls[-1] == ["wscript", path]
    with open(path, newline="") as f:
        text = f.read()
    assert text == get_startup_script_text()
    assert text.startswith('CreateObject("WScript.Shell").Run ""')
    assert text.endswith('""-m"" ""calkit.office_link""", 0, False\r\n')
    stop_at_login()
    assert not os.path.exists(path)
    # Neither on Linux
    monkeypatch.setattr(sys, "platform", "linux")
    assert start_at_login() is None

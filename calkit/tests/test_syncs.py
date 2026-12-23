"""Tests for syncing files with copies edited elsewhere."""

import io
import json
import os
import subprocess
import zipfile
from types import SimpleNamespace

import pytest
import requests
from git import Repo as git_repo
from typer.testing import CliRunner

import calkit
import calkit.google
import calkit.overleaf
import calkit.syncs
from calkit.cli.main import app
from calkit.tests.fake_google_doc import FakeDoc

DOC_ID = "a" * 30
URL = f"https://docs.google.com/document/d/{DOC_ID}/edit"
PATH = "docs/methods.md"
THREAD = "<!-- COMMENT id=c1\n  Ian (2026-12-22 10:00):\n    Why?\n-->\n"
runner = CliRunner()


class FakeHub:
    """The hub's Google routes, with one document."""

    def __init__(self, doc):
        self.doc = doc
        self.calls = []
        self.fail = {}
        # Run right before the next request for each route
        self.before = {}

    def __call__(self, kind, file_id, suffix="", **kwargs):
        assert file_id == DOC_ID
        if kwargs.pop("service", "files") == "docs":
            suffix = f"/docs{suffix}"
        self.calls.append((kind, suffix))
        if suffix in self.before:
            self.before.pop(suffix)()
        if suffix in self.fail:
            raise requests.HTTPError(
                "Failed",
                response=SimpleNamespace(status_code=self.fail[suffix]),
            )
        info = {
            "id": DOC_ID,
            "title": "Methods",
            "kind": "document",
            "url": URL,
            "modified_time": f"2026-12-23T00:00:{self.doc.revision:02d}Z",
        }
        if suffix == "":
            return info
        if suffix == "/export":
            is_md = kwargs["params"]["format"] == "md"
            text = self.doc.to_markdown() if is_md else ""
            return SimpleNamespace(content=text.encode())
        if suffix == "/docs":
            document = self.doc.to_json()
            return {
                "revision_id": document["revisionId"],
                "n_tabs": 1,
                "body": document["body"],
            }
        assert (kind, suffix) == ("post", "/docs/edits")
        body = json.loads(json.dumps(kwargs["json"]))
        for request in body["requests"]:
            assert set(request) <= calkit.google.DOCUMENT_EDITS
        if body["revision_id"] != str(self.doc.revision):
            raise requests.HTTPError(
                "Conflict", response=SimpleNamespace(status_code=409)
            )
        self.doc.update(body["requests"], body["revision_id"])
        info["modified_time"] = f"2026-12-23T00:00:{self.doc.revision:02d}Z"
        return info


def git(*args):
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """A project with a Git remote, and a document it can reach."""
    git("init", "-q", "--bare", "-b", "main", str(tmp_path / "remote.git"))
    project = tmp_path / "project"
    git("init", "-q", "-b", "main", str(project))
    monkeypatch.chdir(project)
    git("remote", "add", "origin", str(tmp_path / "remote.git"))
    (project / "calkit.yaml").write_text("owner: me\nname: project\n")
    git("add", ".")
    git("commit", "-qm", "Start")
    git("push", "-qu", "origin", "main")
    hub = FakeHub(
        FakeDoc(["# Methods", "One two three.", "Four five.", "The end."])
    )
    monkeypatch.setattr("calkit.google.get_file_response", hub)
    monkeypatch.setattr("calkit.google.link_file", lambda file_id: None)
    monkeypatch.setattr("calkit.google.EDIT_WAIT_SECONDS", 0)
    monkeypatch.setattr(
        "calkit.google.add_docx_comments",
        lambda markdown, docx: markdown.replace("Four", THREAD + "Four", 1),
    )
    monkeypatch.setattr(
        "calkit.cli.main.core._warn_on_hub_mismatch", lambda: None
    )
    return hub


def run(*args, exit_code=0):
    res = runner.invoke(app, list(args))
    assert res.exit_code == exit_code, res.output + repr(res.exception)
    # Without the line breaks for the terminal's width
    return res.output


def read():
    with open(PATH, encoding="utf-8") as f:
        return f.read()


def write(text):
    with open(PATH, "w", encoding="utf-8") as f:
        f.write(text)


def test_sync_google_docs(hub):
    out = run("new", "google-docs-sync", URL, PATH)
    assert "docs/methods.md is now synced with Google Docs" in out
    assert calkit.load_calkit_info()["syncs"] == [
        {"kind": "google-docs", "path": PATH, "url": URL}
    ]
    assert THREAD + "Four five." in read()
    assert not git("status", "--porcelain")
    # With nothing to do, nothing is edited or committed
    commit = git("rev-parse", "HEAD")
    assert "already up to date" in run("sync")
    assert git("rev-parse", "HEAD") == commit
    assert git("rev-parse", "origin/main") == commit
    assert hub.doc.revision == 1
    # Edits on both sides end up in both, without committing them first
    write(read().replace("One two", "One 2"))
    hub.doc.blocks[2].chars += [(c, {}) for c in " Six."]
    hub.doc.revision += 1
    status = json.loads(run("status", "-c", "syncs", "--json"))["syncs"][0]
    assert (status["edited_here"], status["edited_there"]) == (True, True)
    assert "edited here and in Google Docs" in run("status", "-c", "syncs")
    out = run("sync")
    assert "brought in edits from Google Docs and sent edits" in out
    assert "One 2 three.\n" in read()
    assert THREAD + "Four five. Six.\n" in read()
    assert "One 2 three." in hub.doc.to_markdown()
    assert "Four five. Six." in hub.doc.to_markdown()
    assert git("rev-parse", "origin/main") == git("rev-parse", "HEAD")
    assert not git("status", "--porcelain")
    assert "up to date" in run("status", "-c", "syncs")
    # The document isn't kept in Git a second time
    assert git("ls-files", ".calkit") == calkit.syncs.get_record_path(DOC_ID)
    # One file can be synced, by path
    write(read().replace("The end.", "The very end."))
    run("sync", PATH)
    assert "The very end." in hub.doc.to_markdown()
    assert "isn't synced with anything" in run("sync", "x.md", exit_code=1)

    # An edit made while sending makes it start over, and one made right
    # after isn't undone by the next sync
    def edit_doc(text):
        def edit():
            hub.doc.blocks[1].chars += [(c, {}) for c in text]
            hub.doc.revision += 1

        return edit

    write(read().replace("very end", "end"))
    hub.before["/docs/edits"] = edit_doc(" During.")
    run("sync")
    assert "One 2 three. During." in read()
    assert "The end." in hub.doc.to_markdown()
    write(read().replace("The end", "This is the end"))

    def edit_later():
        hub.before["/export"] = edit_doc(" After.")

    hub.before["/docs/edits"] = edit_later
    assert "sync again" in run("sync")
    run("sync")
    assert "One 2 three. During. After." in read()
    assert "One 2 three. During. After." in hub.doc.to_markdown()
    assert "This is the end." in hub.doc.to_markdown()


def test_sync_google_docs_elsewhere(hub, tmp_path, monkeypatch):
    """Another clone can tell whose edits are whose, from Git."""
    run("new", "google-docs-sync", URL, PATH)
    results = "The RMS is <!-- ckvalue r.json rms -->1<!-- /ckvalue -->.\n"
    reply = "  Pete (2026-12-23 10:00):\n    Because.\n-->\n"
    text = read().replace("-->\n", reply, 1) + "\n" + results
    write(text)
    run("sync")
    assert "The RMS is 1." in hub.doc.to_markdown()
    record_path = calkit.syncs.get_record_path(DOC_ID)

    def edit_both(n):
        write(read().replace("One two", f"One {n}"))
        hub.doc.blocks[2].chars += [(c, {}) for c in f" Add {n}."]
        hub.doc.revision += 1

    def check(n):
        status = json.loads(run("status", "-c", "syncs", "--json"))["syncs"][0]
        assert (status["edited_here"], status["edited_there"]) == (True, True)
        run("sync")
        assert f"One {n} three." in hub.doc.to_markdown()
        assert f"Add {n}." in read()
        # What's only here isn't taken as removed there
        assert "Because." in read() and results in read()

    def clone(name):
        git("clone", "-q", str(tmp_path / "remote.git"), str(tmp_path / name))
        monkeypatch.chdir(tmp_path / name)

    clone("second")
    assert "up to date" in run("status", "-c", "syncs")
    edit_both(2)
    check(2)
    # Including if what was committed isn't quite what was synced, e.g.,
    # since a formatter changed it
    write(read().replace("One 2", "One two"))
    run("sync")
    with open(record_path) as f:
        record = json.load(f)
    record["blob"] = "0" * 40
    with open(record_path, "w") as f:
        json.dump(record, f)
    write(read().replace("# Methods", "# Methods #"))
    git("commit", "-qam", "Format")
    git("push", "-q")
    clone("third")
    edit_both(3)
    check(3)
    # The first one's copy is out of date once it has what they synced
    monkeypatch.chdir(tmp_path / "project")
    git("pull", "-q")
    assert "up to date" in run("status", "-c", "syncs")
    write(read().replace("One 3", "One two"))
    edit_both(4)
    check(4)
    # Without a way to tell, nothing is guessed
    os.remove(record_path)
    write(read().replace("One 4", "One 5"))
    assert "can't be told" in " ".join(run("sync", exit_code=1).split())
    assert "One 4" in hub.doc.to_markdown()


def test_sync_google_docs_conflict(hub):
    run("new", "google-docs-sync", URL, PATH)
    write(read().replace("One two", "One 2"))
    hub.doc.blocks[1].chars[4:7] = [(c, {}) for c in "zwei"]
    hub.doc.revision += 1
    out = run("sync", exit_code=1)
    assert "nothing was sent" in " ".join(out.split())
    assert "<<<<<<< here\nOne 2 three.\n=======\nOne zwei three." in read()
    assert "2 three" not in hub.doc.to_markdown()
    assert "conflicts to resolve" in run("status", "-c", "syncs")
    # It isn't committed or sent until it's resolved
    assert "still has" in " ".join(run("sync", exit_code=1).split())
    assert "<<<" not in git("show", f"HEAD:{PATH}")
    text = read()
    start, end = text.index("<<<<<<<"), text.index(">>>>>>> Google Docs\n")
    write(text[:start] + "One dos three.\n" + text[end + 20 :])
    run("sync")
    assert "One dos three." in hub.doc.to_markdown()
    assert "One dos three." in git("show", f"HEAD:{PATH}")


def test_sync_google_docs_refused(hub):
    """What stops a sync changes nothing on either side."""
    run("new", "google-docs-sync", URL, PATH)
    before = hub.doc.to_markdown()
    text = read()
    write(text + "\n![Setup](setup.png)\n")
    out = " ".join(run("sync", exit_code=1).split())
    assert "images can't be sent" in out and f"{PATH}, line " in out
    assert hub.doc.to_markdown() == before
    write(text.replace("One", "Won"))
    for suffix, code, message in [
        ("/docs", 404, "hub can't edit Google Docs"),
        ("/export", 503, "Failed"),
    ]:
        hub.fail = {suffix: code}
        assert message in " ".join(run("sync", exit_code=1).split())
        assert hub.doc.to_markdown() == before
        assert read() == text.replace("One", "Won")
    hub.fail = {}
    # A document showing results that are out of date
    results = "The RMS is <!-- ckvalue r.json rms -->1<!-- /ckvalue -->.\n"
    write(text + "\n" + results)
    with open("calkit.yaml", "a") as f:
        f.write(
            "environments:\n  _: {kind: system}\n"
            "pipeline:\n  stages:\n    fit:\n      kind: command\n"
            "      environment: _system\n"
            "      command: echo\n      outputs:\n"
            "        - {path: r.json, storage: git}\n"
        )
    with open("r.json", "w") as f:
        f.write('{"rms": 1}')
    git("add", ".")
    git("commit", "-qm", "Add results")
    subprocess.run(["dvc", "init", "-q"], check=True)
    out = " ".join(run("sync", exit_code=1).split())
    assert "out-of-date stages: fit" in out, out
    run("sync", "--allow-stale")
    assert "The RMS is 1." in hub.doc.to_markdown()
    assert results in read()
    # A file a stage overwrites can't be synced
    with open("calkit.yaml") as f:
        config = f.read()
    with open("calkit.yaml", "w") as f:
        f.write(config.replace("path: r.json", f"path: {PATH}"))
    assert "output of stage 'fit'" in " ".join(
        run("sync", exit_code=1).split()
    )


def test_new_google_docs_sync(hub):
    # In place of a stage exporting the same document, which goes once it
    # has nothing left to export
    stage = {
        "kind": "google-docs-export",
        "url": URL,
        "comments": True,
        "outputs": [{"path": PATH, "storage": "git"}, "docs/methods.pdf"],
    }
    ck_info = {
        "owner": "me",
        "name": "project",
        "pipeline": {"stages": {"export": stage}},
    }

    def save():
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump(ck_info, f)
        git("add", ".")
        git("commit", "-qm", "Add stage")

    save()
    # A file that says something else isn't replaced unless asked
    os.makedirs("docs")
    write("Mine.\n")
    git("add", ".")
    git("commit", "-qm", "Mine")
    out = run("new", "google-docs-sync", URL, PATH, exit_code=1)
    assert "already exists" in out
    assert read() == "Mine.\n"
    out = run("new", "google-docs-sync", URL, PATH, "--overwrite")
    assert "Took docs/methods.md out of stage 'export'" in out
    assert "One two" in read()
    info = calkit.load_calkit_info()
    assert info["pipeline"]["stages"]["export"]["outputs"] == [
        "docs/methods.pdf"
    ]
    out = run("new", "google-docs-sync", URL, PATH, exit_code=1)
    assert "already synced" in out
    stage["outputs"] = stage["outputs"][:1]
    save()
    run("new", "google-docs-sync", URL, PATH, "--no-comments")
    info = calkit.load_calkit_info()
    assert info["pipeline"]["stages"] == {}
    assert info["syncs"][0]["comments"] is False
    assert "COMMENT" not in read()


def test_status(hub, monkeypatch):
    run("new", "google-docs-sync", URL, PATH)
    assert f"{PATH} (Google Docs): up to date" in run("status", "-c", "syncs")
    # An edit here shows at once, and one there when asked for by name,
    # though otherwise Google isn't asked again right away
    n = len(hub.calls)
    write(read().replace("One", "Won"))
    out = run("status")
    assert "edited here" in out and "Run 'calkit sync'" in out
    assert len(hub.calls) == n
    hub.doc.revision += 1
    assert "edited here and in Google Docs" not in run("status")
    status = json.loads(run("status", "-c", "syncs", "--json"))["syncs"][0]
    assert (status["edited_here"], status["edited_there"]) == (True, True)
    # Not reaching Google doesn't fail or hide the rest
    hub.fail = {"": 503}
    for args in [["-c", "syncs"], []]:
        out = run("status", *args)
        assert "edited here (couldn't check Google Docs" in out
    # A mistake in calkit.yaml is said
    with open("calkit.yaml", "a") as f:
        f.write("  - {kind: google-docs, path: x.txt, url: y}\n")
    assert "sync of x.txt" in run("status", "-c", "syncs")
    # A project that syncs nothing has no section for it unless asked
    with open("calkit.yaml", "w") as f:
        f.write("owner: me\nname: project\n")
    assert "Syncs" not in run("status")
    assert "No files are synced" in run("status", "-c", "syncs")


def test_sync_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    assert "nothing to sync" in run("sync")
    assert "No files are synced" in run("status", "-c", "syncs")
    out = run("sync", "--help")
    assert "status" not in out and "overleaf" in out


def test_status_overleaf(tmp_path, monkeypatch):
    """Overleaf is checked for edits in passing, but not every time."""
    paper = "https://www.overleaf.com/project/abc123"
    remote = tmp_path / "abc123"
    git("init", "-q", "-b", "master", str(remote))
    project = tmp_path / "project"
    git("init", "-q", "-b", "main", str(project))
    monkeypatch.chdir(project)
    monkeypatch.setattr(
        "calkit.overleaf.get_git_remote_url",
        lambda project_id, token: remote.as_posix(),
    )
    monkeypatch.setattr(
        "calkit.cli.main.core._warn_on_hub_mismatch", lambda: None
    )
    config = SimpleNamespace(overleaf_token="token", overleaf_session=None)
    monkeypatch.setattr("calkit.config.read", lambda: config)

    def edit_overleaf(text):
        (remote / "main.tex").write_text(text)
        git("-C", str(remote), "add", ".")
        git("-C", str(remote), "commit", "-qm", "Edit")
        return git("-C", str(remote), "rev-parse", "HEAD")

    def set_checked_long_ago():
        os.remove(".calkit/local/syncs.sqlite")

    def get_status():
        res = runner.invoke(app, ["status", "--json"])
        assert res.exit_code == 0, res.output
        [status] = json.loads(res.stdout)["syncs"]
        return (
            status["edited_here"],
            status["edited_there"],
            status["error"],
        )

    commit = edit_overleaf("One\n")
    os.makedirs("paper")
    with open("paper/main.tex", "w") as f:
        f.write("One\n")
    with open("calkit.yaml", "w") as f:
        f.write(f"overleaf_sync:\n  paper:\n    url: {paper}\n")
    with open(".gitignore", "w") as f:
        f.write(".calkit/overleaf\n")
    git("add", ".")
    git("commit", "-qm", "Start")
    # Looking at the status doesn't clone it
    assert get_status() == (None, None, "not synced on this machine yet")
    assert not os.path.isdir(".calkit/overleaf/abc123")
    git("clone", "-q", str(remote), ".calkit/overleaf/abc123")

    def set_synced(commit):
        calkit.overleaf.write_sync_info(
            "paper", {"project_id": "abc123", "last_sync_commit": commit}
        )
        git("add", ".")
        git("commit", "-qm", "Sync paper with Overleaf project")

    set_synced(commit)
    assert get_status() == (False, False, None)
    # An edit there shows once it's time to check again
    edit_overleaf("Two\n")
    assert get_status() == (False, False, None)
    set_checked_long_ago()
    assert get_status() == (False, True, None)
    with open("paper/main.tex", "w") as f:
        f.write("Mine\n")
    assert get_status() == (True, True, None)
    git("checkout", "paper")
    # Not reaching it doesn't hide what's known, or claim there's nothing new
    os.rename(remote, tmp_path / "gone")
    set_checked_long_ago()
    here, there, error = get_status()
    assert (here, there) == (False, True)
    assert "couldn't check Overleaf" in error and len(error) < 200
    os.rename(tmp_path / "gone", remote)
    # Nor does one that's too slow
    monkeypatch.setattr("calkit.syncs.OVERLEAF_QUICK_TIMEOUT_SECONDS", 0)
    set_checked_long_ago()
    assert "took too long" in get_status()[2]
    monkeypatch.setattr("calkit.syncs.OVERLEAF_QUICK_TIMEOUT_SECONDS", 30)
    # A sync going on has it, and isn't waited for
    set_checked_long_ago()
    with calkit.overleaf.lock("abc123"):
        assert calkit.syncs.pull_from_overleaf_quickly("abc123") == ""
    # Without Git access, the project's files are compared with the last ones
    config.overleaf_token, config.overleaf_session = None, "session"
    files = {"main.tex": b"Two\n"}
    n_downloads = 0

    def download(self, project_id, timeout=300):
        nonlocal n_downloads
        n_downloads += 1
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, content in files.items():
                z.writestr(name, content)
        return buf.getvalue()

    monkeypatch.setattr("calkit.overleaf.WebClient.download", download)
    with git_repo(".calkit/overleaf/abc123") as mirror:
        mirror.delete_remote("origin")
        mirror.git.update_ref("refs/calkit/overleaf", "HEAD")
        head = mirror.head.commit.hexsha
    with open("paper/main.tex", "w") as f:
        f.write("Two\n")
    set_synced(head)
    set_checked_long_ago()
    assert get_status() == (False, False, None)
    files["main.tex"] = b"Three\n"
    assert get_status() == (False, False, None)
    assert n_downloads == 1
    set_checked_long_ago()
    assert get_status() == (False, True, None)
    assert n_downloads == 2
    # Not signed in, it says how to
    config.overleaf_session = None
    set_checked_long_ago()
    assert "calkit overleaf login" in get_status()[2]

"""Tests for syncing files with copies edited elsewhere."""

import base64
import copy
import io
import json
import os
import re
import shutil
import subprocess
import zipfile
from types import SimpleNamespace

import pytest
import requests
from git import Repo as git_repo
from PIL import Image
from typer.testing import CliRunner

import calkit
import calkit.google
import calkit.google_docs
import calkit.overleaf
import calkit.syncs
from calkit.cli.main import app
from calkit.tests.fake_google_doc import FakeDoc, Para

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
        # Every thread, or None for a hub that can't get them
        self.comments = None
        # Google says it was edited this much later than it was
        self.delay = 0

    def get_modified_time(self):
        return f"2026-12-23T00:00:{self.doc.revision + self.delay:02d}Z"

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
            "modified_time": self.get_modified_time(),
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
                **{
                    k: document[k]
                    for k in ("body", "text_width", "image_sizes")
                    if k in document
                },
            }
        if suffix == "/docs/comments":
            if self.comments is None:
                raise requests.HTTPError(
                    "Not found", response=SimpleNamespace(status_code=404)
                )
            return copy.deepcopy(self.comments)
        assert (kind, suffix) == ("post", "/docs/edits")
        body = json.loads(json.dumps(kwargs["json"]))
        for request in body["requests"]:
            assert set(request) <= calkit.google.DOCUMENT_EDITS
        if body["revision_id"] != str(self.doc.revision):
            raise requests.HTTPError(
                "Conflict", response=SimpleNamespace(status_code=409)
            )
        images = {k: base64.b64decode(v) for k, v in body["images"].items()}
        self.doc.update(body["requests"], body["revision_id"], images)
        info["modified_time"] = self.get_modified_time()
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
    assert "can't be found" in " ".join(run("sync", exit_code=1).split())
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


@pytest.mark.parametrize("case", ["confirmed", "edited", "lost", "late"])
def test_sync_google_docs_removed_comment(hub, case):
    """A comment on text an edit here replaced is kept, saying so, however
    much is known about what the document has once it's sent.
    """
    run("new", "google-docs-sync", URL, PATH)
    write(read().replace("Four five.", "Something else."))
    to_markdown, update = hub.doc.to_markdown, hub.doc.update
    outs = []
    if case == "edited":

        def edit():
            hub.doc.blocks[1].chars += [(c, {}) for c in " After."]
            hub.doc.revision += 1

        hub.before["/docs/edits"] = lambda: hub.before.update(
            {"/export": edit}
        )
    elif case == "lost":

        def lose(*args):
            update(*args)
            hub.doc.update = update
            raise requests.HTTPError(
                "Lost", response=SimpleNamespace(status_code=502)
            )

        hub.doc.update = lose
        outs.append(run("sync", exit_code=1))
    elif case == "late":
        old = to_markdown()
        hub.doc.to_markdown = lambda: old
    outs.append(run("sync"))
    hub.doc.to_markdown = to_markdown
    assert THREAD in read()
    outs.append(run("sync"))
    assert "Something else." in hub.doc.to_markdown()
    assert THREAD in read()
    out = " ".join(" ".join(outs).split())
    assert "have something Google Docs doesn't" in out
    if case != "late":
        assert out.count("Google Docs no longer shows a comment") == 1
        assert 'it\'s dealt with (Ian: "Why?")' in out


@pytest.mark.parametrize("edited_here", [False, True])
def test_sync_google_docs_detached_comment(hub, edited_here):
    """A comment on text that's gone goes to the top of the file, whichever
    side took it out, and still gets replies, until it's resolved.
    """
    message = {"author": "Ian", "created": "2026-12-22T10:00:30Z"}
    comment = {"id": "x", **message, "text": "Why?", "resolved": False}
    hub.comments = [{**comment, "replies": []}]
    run("new", "google-docs-sync", URL, PATH)
    # While it's on text it's only there
    assert read().count("COMMENT") == 1
    assert THREAD + "Four five." in read()
    if edited_here:
        write(read().replace("Four five.", "Something else."))
        out = " ".join(run("sync").split())
        assert "now at the top of docs/methods.md" in out
        assert '(Ian: "Why?")' in out
    else:
        hub.doc.blocks[2].chars = [(c, {}) for c in "Something else."]
        hub.doc.revision += 1
        run("sync")
    detached = THREAD.replace("id=c1", "id=c1 highlight={detached: true}")
    assert read().startswith(detached + "# Methods\n")
    assert read().count("COMMENT") == 1
    assert "\nSomething else.\n" in read()
    out = run("sync")
    assert "already up to date" in out and "Warning" not in out
    # A reply there comes in, though nothing else changed
    reply = {"author": "Pete", "created": "2026-12-23T08:00:00Z"}
    hub.comments[0]["replies"] = [{**reply, "text": "Because."}]
    assert "brought in edits" in run("sync")
    assert "  Pete (2026-12-23 08:00):\n    Because.\n-->\n# M" in read()
    # It isn't lost if comments can't be read for a while
    comments, hub.comments = hub.comments, None
    before = read()
    run("sync")
    assert read() == before
    hub.comments = comments
    hub.comments[0]["resolved"] = True
    out = " ".join(run("sync").split())
    assert "was taken out of the file" in out and "Because." in out
    assert "COMMENT" not in read()
    assert "already up to date" in run("sync")


def test_sync_google_docs_deleted_comment(hub, monkeypatch):
    """One that's gone from the document isn't taken out without saying what
    it was.
    """
    run("new", "google-docs-sync", URL, PATH)
    monkeypatch.setattr(
        "calkit.google.add_docx_comments", lambda markdown, docx: markdown
    )
    hub.doc.revision += 1
    out = " ".join(run("sync").split())
    assert 'was taken out of the file (Ian: "Why?")' in out
    assert "COMMENT" not in read()


def test_sync_google_docs_list_to_paragraphs(hub, monkeypatch):
    """Someone made a list's items paragraphs in the document and commented
    on one, and the next sync, with nothing changed here, joined them all
    into one paragraph there, which deleted what the comment was on.
    """

    def add_comments(markdown, docx):
        # Google leaves out a comment once all of what it's on is gone
        for block in hub.doc.blocks:
            text = "".join(c for c, s in block.chars if "comment" in s)
            if text:
                lines = markdown.split("\n")
                n = next(i for i, ln in enumerate(lines) if text in ln)
                lines.insert(n, THREAD.rstrip())
                return "\n".join(lines)
        return markdown

    def get_doc():
        return [
            ("".join(c for c, _ in b.chars), b.bullet) for b in hub.doc.blocks
        ]

    monkeypatch.setattr("calkit.google.add_docx_comments", add_comments)
    items = [
        "**Speed:** It takes seconds.",
        "**Use:** It has instructions.",
        "**Models:** They have curved flow in them.",
    ]
    hub.doc = FakeDoc(["Intro:", *(f"- {i}" for i in items), "The end."])
    run("new", "google-docs-sync", URL, PATH)
    # As a formatter leaves it
    write(re.sub(r" +$", "", read(), flags=re.M))
    run("sync")
    assert "\n".join(f"* {i}" for i in items) in read()
    for block in hub.doc.blocks[1:4]:
        block.bullet = None
    chars = hub.doc.blocks[3].chars
    at = "".join(c for c, _ in chars).index("curved flow")
    for n in range(at, at + len("curved flow")):
        chars[n] = (chars[n][0], {"comment": "c1"})
    hub.doc.revision += 1
    before = get_doc()
    hub.calls.clear()
    out = run("sync")
    assert "brought in edits from Google Docs" in out
    assert "sent edits" not in out
    assert ("post", "/docs/edits") not in hub.calls
    assert get_doc() == before
    text = re.sub(r" +$", "", read(), flags=re.M)
    assert "\n\n".join([*items[:2], THREAD + items[2]]) in text
    # Nor does an edit made here to something else touch them
    write(read().replace("The end.", "The very end."))
    out = run("sync")
    assert "sent edits" in out
    assert "no longer" not in out
    assert get_doc() == [*before[:-1], ("The very end.", None)]
    assert THREAD in read()
    assert THREAD.rstrip() in add_comments(hub.doc.to_markdown(), "")


@pytest.mark.parametrize("edited_here", [False, True])
def test_sync_google_docs_garbled(hub, monkeypatch, edited_here):
    """Whatever's wrong with a merge, what's in the document that wasn't
    changed here is never undone.
    """
    run("new", "google-docs-sync", URL, PATH)
    if edited_here:
        write(read().replace("One two", "One 2"))

    def merge(base, local, remote, **kwargs):
        return calkit.google_docs.Merged(remote.replace("\n\n", "\n"))

    hub.doc.blocks[3].chars += [(c, {}) for c in " More."]
    hub.doc.revision += 1
    monkeypatch.setattr("calkit.google_docs.merge", merge)
    before, there = read(), hub.doc.to_markdown()
    hub.calls.clear()
    out = " ".join(run("sync", exit_code=1).split())
    assert "nothing was synced" in out
    assert ("post", "/docs/edits") not in hub.calls
    assert read() == before
    assert hub.doc.to_markdown() == there


@pytest.mark.parametrize("edited_here", [False, True])
@pytest.mark.parametrize(
    "case",
    [
        "first-row",
        "new-row",
        "no-header",
        "new-header",
        "numbers",
        "heading",
        "nested",
        "nested-edit",
        "nested-new",
        "value",
    ],
)
def test_sync_google_docs_keeps_blocks(hub, monkeypatch, case, edited_here):
    """Edits someone made in the document that change what's beside them in
    the file don't garble either.
    """
    monkeypatch.setattr(
        "calkit.google.add_docx_comments", lambda markdown, docx: markdown
    )
    table = [["Name", "Mass"], ["A", "one"], ["B", "two"]]
    blocks: list = {
        "row": [table],
        "header": [table],
        "numbers": ["1. One.", "1. Two.", "1. Three."],
        "heading": ["## Scope", "The scope is this."],
        "nested": ["- Parent.", "  - Child.", "  - Other."],
        "value": ["- It is 12.5 now.", "- Two."],
    }[case.split("-")[-1 if "ow" in case or "header" in case else 0]]
    hub.doc = FakeDoc(["Intro.", *blocks, "The end."])
    run("new", "google-docs-sync", URL, PATH)
    # As someone could write it
    text = re.sub(r" +$", "", read(), flags=re.M)
    for old, new in [
        ("1. Two", "2. Two"),
        ("1. Three", "3. Three"),
        ("## Scope\n\n", "## Scope\n"),
        ("  * ", "    * "),
        ("12.5", "<!-- ckvalue r.json x -->12.5<!-- /ckvalue -->"),
        ("| :---- | :---- |", "|---|---|"),
    ]:
        text = text.replace(old, new)
    write(re.sub(r"^( *)\* ", r"\1- ", text, flags=re.M))
    run("sync")
    if edited_here:
        write(read().replace("The end.", "The very end."))
    block = hub.doc.blocks[1]
    if case == "first-row":
        del block.rows[1]
    elif case == "no-header":
        del block.rows[0]
    elif case in ("new-row", "new-header"):
        n = int(case == "new-row")
        block.rows.insert(n, [[Para([(c, {})])] for c in "xy"])
    elif case == "nested-edit":
        hub.doc.blocks[2].chars += [(c, {}) for c in " More."]
    elif case == "nested-new":
        new = Para([(c, {}) for c in "New."], bullet=(1, False))
        hub.doc.blocks.insert(2, new)
    elif case == "heading":
        block.named = "NORMAL_TEXT"
    else:
        block.bullet = None
    hub.doc.revision += 1
    expected = hub.doc.to_markdown()
    hub.calls.clear()
    run("sync")
    if edited_here:
        expected = expected.replace("The end.", "The very end.")
    assert (("post", "/docs/edits") in hub.calls) == edited_here
    assert hub.doc.to_markdown() == expected
    assert calkit.google_docs.is_same_text(read(), expected)
    # How the file is written stays
    is_table = case.endswith(("row", "header"))
    assert read().count("|---|---|") == is_table
    if is_table:
        # In one piece
        assert "|\n\n|" not in read()
    if case.startswith("nested-"):
        assert "\n    - " in read() and "  * " not in read()
    assert ("<!-- ckvalue" in read()) == (case == "value")


def test_sync_google_docs_nested_in_number(hub, monkeypatch):
    """A sub-bullet added under a numbered step comes in, though the file's
    others, under bullets, aren't indented as far as it must be.
    """
    monkeypatch.setattr(
        "calkit.google.add_docx_comments", lambda markdown, docx: markdown
    )
    blocks = [
        "- Rotor.",
        "  - Three blades.",
        "Steps:",
        "1. Build.",
        "1. Test.",
    ]
    hub.doc = FakeDoc(["Intro.", *blocks, "The end."])
    run("new", "google-docs-sync", URL, PATH)
    new = Para([(c, {}) for c in "Order parts."], bullet=(1, False))
    hub.doc.blocks.insert(5, new)
    hub.doc.revision += 1
    hub.calls.clear()
    run("sync")
    assert ("post", "/docs/edits") not in hub.calls
    assert "1. Build.  \n   * Order parts.  \n1. Test." in read()


@pytest.mark.parametrize("side", ["here", "Google Docs"])
def test_sync_google_docs_resolved_beside(hub, monkeypatch, side):
    """A conflict resolved as told, whichever way, doesn't join what was
    kept with what's beside it, which would then be sent as an edit made here.
    """
    monkeypatch.setattr(
        "calkit.google.add_docx_comments", lambda markdown, docx: markdown
    )
    hub.doc = FakeDoc(["Intro.", "- It matters.", "- It takes 5 s.", "End."])
    run("new", "google-docs-sync", URL, PATH)
    write(re.sub(r" +$", "", read(), flags=re.M))
    run("sync")
    write(read().replace("takes 5", "takes 7"))
    hub.doc.blocks[2] = Para([(c, {}) for c in "It takes ages s."])
    hub.doc.revision += 1
    run("sync", exit_code=1)
    m = re.search(
        r"<{7} here\n(?P<here>.*?)={7}\n(?P<there>.*?)>{7} Google Docs\n",
        read(),
        flags=re.S,
    )
    assert m is not None
    kept = m["here" if side == "here" else "there"]
    write(read().replace(m[0], kept))
    run("sync")
    text = hub.doc.to_markdown()
    assert "* It matters.  \n" in text
    expected = "* It takes 7 s.  " if side == "here" else "It takes ages s."
    assert f"\n{expected}\n\nEnd." in text


def test_sync_google_docs_repeated_text(hub):
    """Replacing one of two paragraphs that say the same isn't refused."""
    hub.doc = FakeDoc(["Four.", "## Scope", "## Schedule", "TBD.", "End."])
    run("new", "google-docs-sync", URL, PATH)
    write(read().replace("TBD.", "It takes a year."))
    hub.doc.blocks.insert(2, Para([(c, {}) for c in "TBD."]))
    hub.doc.revision += 1
    run("sync")
    text = hub.doc.to_markdown()
    assert "## Scope\n\nTBD.\n\n## Schedule\n\nIt takes a year." in text


def test_sync_google_docs_resolved_comment(hub, monkeypatch):
    """A comment resolved in the document after a sync that couldn't tell
    what the document had is resolved in the file.
    """
    run("new", "google-docs-sync", URL, PATH)
    write(read().replace("The end.", "The very end."))

    def edit():
        hub.doc.blocks[1].chars += [(c, {}) for c in " After."]
        hub.doc.revision += 1

    hub.before["/docs/edits"] = lambda: hub.before.update({"/export": edit})
    assert "sync again" in run("sync")
    resolved = THREAD.replace("id=c1", "id=c1 resolved=true")
    monkeypatch.setattr(
        "calkit.google.add_docx_comments",
        lambda markdown, docx: markdown.replace("Four", resolved + "Four", 1),
    )
    hub.doc.revision += 1
    run("sync")
    assert "resolved" in read().split("Ian")[0]
    assert "Warning" not in run("sync")


def test_sync_google_docs_status_after_resume(hub, monkeypatch):
    """What someone edited after a sync that was cut short is still seen as
    to be brought in, if finishing it is all that could be done.
    """
    run("new", "google-docs-sync", URL, PATH)
    write(read().replace("The end.", "The very end."))
    update = hub.doc.update

    def lose(*args):
        update(*args)
        hub.doc.update = update
        raise requests.HTTPError(
            "Lost", response=SimpleNamespace(status_code=502)
        )

    hub.doc.update = lose
    run("sync", exit_code=1)
    hub.doc.blocks[1].chars += [(c, {}) for c in " After."]
    hub.doc.revision += 1
    merge = calkit.google_docs.merge

    def garble(*args, **kwargs):
        merged = merge(*args, **kwargs)
        merged.garbled = "One"
        return merged

    monkeypatch.setattr("calkit.google_docs.merge", garble)
    assert "nothing was synced" in " ".join(run("sync", exit_code=1).split())
    monkeypatch.setattr("calkit.google_docs.merge", merge)
    status = json.loads(run("status", "-c", "syncs", "--json"))["syncs"][0]
    assert (status["edited_here"], status["edited_there"]) == (False, True)
    run("sync")
    assert "One two three. After." in read()


@pytest.mark.parametrize("new", ["12", "", "2.5", "99.9"])
def test_sync_google_docs_restored_value(hub, new):
    """A value changed in the document is put back, whatever it was changed
    to, with nothing changed here.
    """
    hub.doc = FakeDoc(["Four.", "The RMS was 12.5 m/s at the hub.", "End."])
    run("new", "google-docs-sync", URL, PATH)
    marked = "<!-- ckvalue r.json rms -->12.5<!-- /ckvalue -->"
    write(read().replace("12.5", marked))
    run("sync")
    before = hub.doc.to_markdown()
    chars = hub.doc.blocks[1].chars
    chars[12:16] = [(c, {}) for c in new]
    hub.doc.revision += 1
    out = " ".join(run("sync").split())
    assert "12.5, which the pipeline fills in, was changed" in out
    assert hub.doc.to_markdown().replace("  ", " ") == before
    assert f"was {marked} m/s" in read()


@pytest.mark.parametrize("value", ["12.5", "12.5 m/s"])
@pytest.mark.parametrize(
    "new",
    [
        "The RMS was unexpectedly large, see Ben's note.",
        "The RMS was unknown m/s at the hub.",
        "The RMS was 3 times that at the tip.",
        "The RMS was too high at the hub.",
        "We cut this.",
    ],
)
def test_sync_google_docs_rewritten_value(hub, new, value):
    """A sentence rewritten without the value in it isn't undone or mixed
    with what it was.
    """
    hub.doc = FakeDoc(["Four.", "The RMS was 12.5 m/s at the hub.", "End."])
    run("new", "google-docs-sync", URL, PATH)
    marked = f"<!-- ckvalue r.json rms -->{value}<!-- /ckvalue -->"
    write(read().replace(value, marked))
    run("sync")
    hub.doc.blocks[1].chars = [(c, {}) for c in new]
    hub.doc.revision += 1
    before = hub.doc.to_markdown()
    hub.calls.clear()
    runner.invoke(app, ["sync"])
    assert ("post", "/docs/edits") not in hub.calls
    assert hub.doc.to_markdown() == before
    assert new in read()


def test_sync_google_docs_line_breaks(hub):
    # A paragraph split with line breaks in Google Docs is exported as
    # several, so taking one out is refused, saying why
    hub.doc = FakeDoc(
        ["# Methods", "One two.\x0b\x0bThree four.\x0b", "The end."]
    )
    run("new", "google-docs-sync", URL, PATH)
    assert "One two.\n\nThree four.\n" in read()
    before = hub.doc.to_markdown()
    write(read().replace("Three four.\n", ""))
    out = " ".join(run("sync", exit_code=1).split())
    assert "(Three four.): it's part of a paragraph split with" in out, out
    assert "(Shift+Enter)" in out
    assert hub.doc.to_markdown() == before


def test_sync_google_docs_refused(hub):
    """What stops a sync changes nothing on either side."""
    run("new", "google-docs-sync", URL, PATH)
    before = hub.doc.to_markdown()
    text = read()
    with open("docs/fake.png", "w") as f:
        f.write("Not an image")
    make_image("other.png")
    for name, message in [
        ("setup.png", "docs/setup.png doesn't exist; run 'calkit pull'"),
        ("setup.svg", "must be PNG, JPEG, or GIF"),
        ("fake.png", "can't be read"),
        ("https://x.test/a.png", "only images in the project"),
        ("../../a.png", "isn't in the project"),
    ]:
        write(text + f"\n![Setup]({name})\n")
        out = " ".join(run("sync", exit_code=1).split())
        assert message in out and f"{PATH}, line " in out
        assert "\ufffc" not in out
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


def edit_doc(hub, block, old, new):
    p = hub.doc.blocks[block]
    at = "".join(c for c, _ in p.chars).index(old)
    p.chars[at : at + len(old)] = [(c, {}) for c in new]
    hub.doc.revision += 1


def edit_file(old, new):
    assert old in read()
    write(read().replace(old, new))


def clone_project(tmp_path, monkeypatch, name, *args):
    url = f"file://{tmp_path / 'remote.git'}"
    git("clone", "-q", *args, url, str(tmp_path / name))
    monkeypatch.chdir(tmp_path / name)


def test_sync_google_docs_discarded_conflict(hub):
    run("new", "google-docs-sync", URL, PATH)
    edit_file("One two", "One 2")
    edit_doc(hub, 1, "two", "zwei")
    edit_doc(hub, 3, "The end", "The very end")
    # A file from before the conflicts isn't one with them resolved, so
    # what else was edited in the document isn't undone
    for _ in range(2):
        assert "changed the same text" in run("sync", exit_code=1)
        assert "The very end" in read()
        git("checkout", "--", PATH)
    assert "One zwei" in hub.doc.to_markdown()
    assert "The very end" in hub.doc.to_markdown()
    # Resolved by keeping what was here
    run("sync", exit_code=1)
    text = read()
    start, middle = text.index("<<<<<<<"), text.index("=======")
    end = text.index(">>>>>>> Google Docs\n") + len(">>>>>>> Google Docs\n")
    ours = text[start:middle].split("\n", 1)[1]
    write(text[:start] + ours + text[end:])
    run("sync")
    for t in [read(), hub.doc.to_markdown()]:
        assert "One 2" in t and "The very end" in t


@pytest.mark.parametrize("side", ["file", "doc"])
def test_sync_google_docs_resolved_elsewhere(hub, tmp_path, monkeypatch, side):
    run("new", "google-docs-sync", URL, PATH)
    edit_file("One two", "One 2")
    edit_doc(hub, 1, "two", "zwei")
    run("sync", exit_code=1)
    # Resolved with the document's version, which other clones know too
    text = read()
    start, middle = text.index("<<<<<<<"), text.index("=======\n") + 8
    end = text.index(">>>>>>> Google Docs\n")
    write(text[:start] + text[middle:end] + text[end + 20 :])
    run("sync")
    clone_project(tmp_path, monkeypatch, "clone")
    if side == "file":
        edit_file("zwei", "two")
    else:
        edit_doc(hub, 1, "zwei", "two")
    run("sync")
    assert "One two" in read() and "One two" in hub.doc.to_markdown()


@pytest.mark.parametrize("how", ["shallow", "squashed"])
def test_sync_google_docs_missing_history(hub, tmp_path, monkeypatch, how):
    run("new", "google-docs-sync", URL, PATH)
    git("push", "-q")
    git("checkout", "-qb", "feature")
    git("push", "-qu", "origin", "feature")
    edit_file("One two", "One 2")
    run("sync")
    edit_file("The end", "The very end")
    git("commit", "-qam", "Edit after syncing")
    git("checkout", "-q", "main")
    if how == "squashed":
        git("merge", "-q", "--squash", "feature")
        git("commit", "-qm", "Squash")
    else:
        git("merge", "-q", "feature")
    git("push", "-q")
    git("push", "-q", "origin", ":feature")
    args = ["--depth", "1"] if how == "shallow" else []
    clone_project(tmp_path, monkeypatch, "clone", *args)
    # The edit since isn't taken for one the document undid
    assert "can't be found" in run("sync", exit_code=1)
    assert "The very end" in read()
    assert "The end" in hub.doc.to_markdown()


@pytest.mark.parametrize("fails", ["response", "export", "process", "send"])
def test_sync_google_docs_cut_short(hub, monkeypatch, fails):
    run("new", "google-docs-sync", URL, PATH)
    make_image("docs/a.png")
    write(read() + "\nNew one.\n\n![](a.png)\n")
    edit_doc(hub, 3, "The end", "The very end")
    update, save = hub.doc.update, calkit.syncs.save_synced

    def lose_response(*args):
        if fails != "send":
            update(*args)
        raise requests.ConnectionError("Lost")

    def fail_export(*args):
        update(*args)
        hub.fail["/export"] = 503

    def stop(*args, **kwargs):
        raise KeyboardInterrupt

    if fails in ("response", "send"):
        hub.doc.update = lose_response
        assert "sync again" in run("sync", exit_code=1)
    elif fails == "export":
        hub.doc.update = fail_export
        run("sync")
    else:
        monkeypatch.setattr(calkit.syncs, "save_synced", stop)
        runner.invoke(app, ["sync"])
        monkeypatch.setattr(calkit.syncs, "save_synced", save)
    hub.doc.update, hub.fail = update, {}
    # An edit since is kept too, and nothing is there twice
    edit_file("Four", "4")
    run("sync")
    for text in [read(), hub.doc.to_markdown()]:
        assert text.count("New one.") == 1
        assert "The very end" in text and "4 five" in text
    assert read().count("![") == 1
    assert len(hub.doc.get_shown_images()) == 1
    assert "already up to date" in run("sync")


def test_sync_google_docs_edited_during(hub, tmp_path, monkeypatch):
    run("new", "google-docs-sync", URL, PATH)
    edit_doc(hub, 1, "two", "zwei")
    make_image("docs/a.png")
    write(read().replace("Four", "4") + "\n![](a.png)\n")

    def save():
        edit_file("The end", "The very end")
        make_image("docs/a.png", "blue")

    hub.before["/docs/edits"] = save
    run("sync")
    # Kept, but not said to have been sent, here or in another clone
    assert "One zwei" in read() and "The very end" in read()
    assert "The very end" not in hub.doc.to_markdown()
    git("add", ".")
    git("commit", "-qm", "New image")
    run("sync")
    assert "The very end" in hub.doc.to_markdown()
    with open("docs/a.png", "rb") as f:
        assert hub.doc.get_shown_images()[0]["data"] == f.read()
    clone_project(tmp_path, monkeypatch, "clone")
    assert "already up to date" in run("sync")


def test_sync_google_docs_late_export(hub):
    run("new", "google-docs-sync", URL, PATH)
    export, old = hub.doc.to_markdown, hub.doc.to_markdown()
    edit_file("The end", "The very end")
    hub.doc.to_markdown = lambda: old
    run("sync")
    assert "caught up" in run("sync", exit_code=1)
    assert "The very end" in read()
    hub.doc.to_markdown = export
    assert "already up to date" in run("sync")


def test_sync_google_docs_older_image(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(
        calkit.core, "get_dvc_size_thresh_bytes", lambda path: 100
    )
    dvc = ["dvc", "remote", "add", "-q", "-d", "r", str(tmp_path / "dvc")]
    subprocess.run(["dvc", "init", "-q"], check=True)
    subprocess.run(dvc, check=True)
    git("add", ".")
    git("commit", "-qm", "Use DVC")
    run("new", "google-docs-sync", URL, PATH)
    image = "docs/a.png"
    make_image(image)
    write(read() + "\n![](a.png)\n")
    # Pushed to DVC along with what points to it
    run("sync", PATH)
    clone_project(tmp_path, monkeypatch, "clone")
    subprocess.run(["dvc", "pull", "-q"], check=True)
    monkeypatch.chdir(tmp_path / "project")
    new = make_image(image, "blue")
    run("sync", PATH)
    monkeypatch.chdir(tmp_path / "clone")
    # The one here is only older, not an edit
    with open(f"{image}.dvc") as f:
        before = f.read()
    assert "calkit pull" in run("sync", PATH, exit_code=1)
    assert hub.doc.get_shown_images()[0]["data"] == new
    with open(f"{image}.dvc") as f:
        assert f.read() != before
    subprocess.run(["dvc", "pull", "-q"], check=True)
    assert "already up to date" in run("sync", PATH)
    # Edited here
    new = make_image(image, "green")
    run("sync", PATH)
    assert hub.doc.get_shown_images()[0]["data"] == new


def test_sync_google_docs_resized_image(hub):
    from PIL import Image, ImageDraw, PngImagePlugin

    def draw(color, note="", path="docs/a.png"):
        image = Image.new("RGB", (600, 300), "white")
        shape = ImageDraw.Draw(image)
        shape.rectangle([60, 40, 300, 200], fill=color)
        shape.line([10, 290, 590, 20], fill="black", width=5)
        info = PngImagePlugin.PngInfo()
        info.add_text("Made", note)
        image.save(path, pnginfo=info)
        with open(path, "rb") as f:
            return f.read()

    hub.doc.scales_images = True
    run("new", "google-docs-sync", URL, PATH)
    data = draw("red")
    write(read() + "\n![](a.png)\n")
    run("sync")
    assert "already up to date" in run("sync")
    (image,) = hub.doc.get_shown_images()
    # Google exports one as large as it's shown, which isn't a new version
    # to replace the file with
    for size in ([225, 112.5], [90, 45], [450, 225]):
        image["size"] = size
        hub.doc.revision += 1
        assert "already up to date" in run("sync")
        with open("docs/a.png", "rb") as f:
            assert f.read() == data
        assert not os.path.exists("docs/img")
        assert not git("status", "--porcelain")
        assert "up to date" in run("status", "-c", "syncs")
    record = calkit.syncs.get_synced(PATH, DOC_ID)
    assert record is not None
    assert len(record.images["a.png"].exported) == 1
    # Written again with only its metadata changed, there's nothing to send
    revision = hub.doc.revision
    draw("red", note="Later")
    run("sync")
    assert hub.doc.revision == revision
    # A new version is still sent, and keeps its size there
    data = draw("blue")
    run("sync")
    assert hub.doc.get_shown_images()[0]["data"] == data
    assert hub.doc.get_shown_images()[0]["size"] == [450, 225]
    # One put in its place there is brought in, as large as it was or not
    for color, size in [("green", [450, 225]), ("black", [300, 150])]:
        image = hub.doc.get_shown_images()[0]
        image["data"] = draw(color, path="docs/new.png")
        image["size"] = size
        os.remove("docs/new.png")
        hub.doc.revision += 1
        assert "brought in edits" in run("sync")
        with Image.open("docs/a.png") as im:
            assert im.size == tuple(round(s * 96 / 72) for s in size)
            assert (
                im.convert("RGB").getpixel((100, 60))
                == {
                    "green": (0, 128, 0),
                    "black": (0, 0, 0),
                }[color]
            )


def test_sync_google_docs_outside(hub, tmp_path):
    # Links in the project mustn't have anything written, or sent, elsewhere
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "secret.md").write_text("Secret")
    os.makedirs("docs")
    os.symlink(tmp_path / "other", "docs/img")
    run("new", "google-docs-sync", URL, PATH)
    hub.doc.blocks.insert(2, Para([hub.doc.add_image(b"image")]))
    hub.doc.revision += 1
    assert "outside the project" in run("sync", exit_code=1)
    assert os.listdir(tmp_path / "other") == ["secret.md"]
    os.remove(PATH)
    os.symlink(tmp_path / "other" / "secret.md", PATH)
    assert "is a link" in run("sync", exit_code=1)
    assert "Secret" not in hub.doc.to_markdown()


def test_sync_google_docs_subproject(hub, monkeypatch):
    # In a folder of a repo that has a file by the same path
    os.makedirs("docs")
    write("Not this\n")
    os.makedirs("sub")
    with open("sub/calkit.yaml", "w") as f:
        f.write("owner: me\nname: sub\n")
    git("add", ".")
    git("commit", "-qm", "Add subproject")
    monkeypatch.chdir("sub")
    run("new", "google-docs-sync", URL, PATH)
    edit_file("The end", "The very end")
    run("sync")
    assert "The very end" in hub.doc.to_markdown()
    assert not git("status", "--porcelain")
    monkeypatch.chdir("docs")
    assert "isn't the project's folder" in run("sync", exit_code=1)


def test_sync_git_problems(hub, tmp_path, monkeypatch):
    run("new", "google-docs-sync", URL, PATH)
    git("push", "-q")
    # A hook that finds a problem with the file only stops its sync
    hook = tmp_path / "project" / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    edit_file("The end", "The very end")
    out = run("sync", exit_code=1)
    assert "Not synced: docs/methods.md" in out and "Pushing to Git" in out
    assert "The end" in hub.doc.to_markdown()
    hook.unlink()
    # Nor does a branch that's behind stop what else there is, though it's
    # checked without commits too
    git("commit", "-qam", "Edit")
    git("checkout", "-qb", "feature")
    git("checkout", "-q", "main")
    git("commit", "-q", "--allow-empty", "-m", "More")
    git("push", "-q")
    git("checkout", "-q", "feature")
    git("push", "-qu", "origin", "feature")
    for args in [[], ["--no-commit"]]:
        assert "no branches" in run("sync", *args, exit_code=1)
    assert "The end" in hub.doc.to_markdown()
    git("checkout", "-q", "--detach")
    assert "Check out a branch" in run("sync", exit_code=1)
    git("checkout", "-q", "main")
    with open(".git/MERGE_HEAD", "w") as f:
        f.write(git("rev-parse", "HEAD"))
    assert "merge is in progress" in run("sync", exit_code=1)


@pytest.mark.parametrize(
    "path, text, problem",
    [
        ("calkit.yaml", "syncs: 3\n", "must be a list"),
        ("calkit.yaml", "publications:\noverleaf_sync:\n", None),
        ("calkit.yaml", "overleaf_sync: {paper: {url: }}\n", None),
        (".calkit/overleaf-sync.json", "<<<<<<< a", "merge conflicts"),
        (f".calkit/google/syncs/{DOC_ID}.json", "{", "Expecting"),
        (PATH, b"\xff\xfe", "decode"),
    ],
)
def test_status_unreadable(hub, path, text, problem):
    # Whatever is wrong with a sync is said, along with everything else
    run("new", "google-docs-sync", URL, PATH)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(text if isinstance(text, bytes) else text.encode())
    out = run("status")
    assert "Pipeline" in out or "pipeline" in out
    if problem:
        assert problem in " ".join(out.split())


def make_image(path, color="red", size=(200, 100), dpi=100):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    image = Image.new("RGB", size, color)
    image.save(path, dpi=(dpi, dpi))
    with open(path, "rb") as f:
        return f.read()


def test_sync_google_docs_images(hub, tmp_path, monkeypatch):
    """Figures and images are synced both ways, but not over the
    pipeline's.
    """
    # One from the document gets a file beside the Markdown
    photo = make_image("photo.png", "blue")
    os.remove("photo.png")
    hub.doc.blocks.insert(2, Para([hub.doc.add_image(photo)]))
    out = run("new", "google-docs-sync", URL, PATH)
    assert "images are in docs/img/methods.md" in " ".join(out.split())
    first = "docs/img/methods.md/1.png"

    def read_bytes(path):
        with open(path, "rb") as f:
            return f.read()

    assert "![](img/methods.md/1.png)" in read()
    assert read_bytes(first) == b"copy of " + photo
    assert first in git("ls-files")
    assert not git("status", "--porcelain")
    assert "up to date" in run("status", "-c", "syncs")
    assert "already up to date" in run("sync")
    record_path = f".calkit/google/syncs/{DOC_ID}.json"
    with open(record_path) as f:
        assert set(json.load(f)["images"]) == {"img/methods.md/1.png"}

    def edit_doc(n, data):
        """Someone swaps an image for another, in the same place."""
        hub.doc.get_shown_images()[n]["data"] = data
        hub.doc.revision += 1

    # A new version there replaces the file
    edit_doc(0, photo + b"2")
    assert "brought in edits" in run("sync", PATH)
    assert read_bytes(first) == b"copy of " + photo + b"2"
    assert not git("status", "--porcelain")
    # One added here is sent, along with what the pipeline made
    with open("calkit.yaml", "a") as f:
        f.write(
            "environments:\n  _: {kind: system}\n"
            "pipeline:\n  stages:\n    plot:\n      kind: command\n"
            "      environment: _system\n"
            "      command: echo\n      outputs:\n"
            "        - {path: figures/power.png, storage: git}\n"
        )
    power = make_image("figures/power.png")
    sketch = make_image("docs/sketch.png", "green", (720, 720), 72)
    git("add", "calkit.yaml", "figures")
    git("commit", "-qm", "Add figure")
    write(
        read()
        + "\n![Power](../figures/power.png)\n\n![Sketch](sketch.png) too\n"
    )
    subprocess.run(["dvc", "init", "-q"], check=True)
    git("commit", "-qm", "Set up DVC")
    out = " ".join(run("sync", PATH, exit_code=1).split())
    assert "out-of-date stages: plot" in out
    assert len(hub.doc.get_shown_images()) == 1
    git("add", "dvc.yaml")
    git("commit", "-qm", "Compile pipeline")
    monkeypatch.setattr("calkit.syncs.get_stale_stages", lambda *args: [])
    out = run("sync", PATH)
    assert "brought in" not in out and "sent edits" in out
    images = hub.doc.get_shown_images()
    assert [im["data"] for im in images[1:]] == [power, sketch]
    # As large as they're made to be, or as fits
    assert [im["size"] for im in images[1:]] == [[144, 72], [468, 468]]
    # One that isn't the pipeline's is committed with the file
    assert "docs/sketch.png" in git("ls-files")
    assert not git("status", "--porcelain")
    assert "up to date" in run("status", "-c", "syncs")
    n_calls = len(hub.calls)
    assert "already up to date" in run("sync", PATH)
    assert ("post", "/docs/edits") not in hub.calls[n_calls:]
    # A new version is too, as large as someone made it there
    images[1]["size"] = [100, 50]
    power = make_image("figures/power.png", "yellow")
    git("commit", "-qam", "Update figure")
    status = json.loads(run("status", "-c", "syncs", "--json"))["syncs"][0]
    assert (status["edited_here"], status["edited_there"]) == (True, False)
    run("sync", PATH)
    images = hub.doc.get_shown_images()
    assert (images[1]["data"], images[1]["size"]) == (power, [100, 50])
    # One swapped there for something else is put back
    edit_doc(1, photo)
    out = " ".join(run("sync", PATH).split())
    assert "comes from stage 'plot'" in out and "put back" in out
    assert hub.doc.get_shown_images()[1]["data"] == power
    assert read_bytes("figures/power.png") == power
    assert "already up to date" in run("sync", PATH)

    # Someone else who has only what's in Git can tell which is which
    def clone(name):
        git("clone", "-q", str(tmp_path / "remote.git"), str(tmp_path / name))
        monkeypatch.chdir(tmp_path / name)

    clone("second")
    assert "up to date" in run("status", "-c", "syncs")
    assert "already up to date" in run("sync", PATH)
    # One changed on both sides is for them to choose, with both here
    mine = make_image("docs/sketch.png", "black")
    edit_doc(2, sketch + b"3")
    out = " ".join(run("sync", PATH, exit_code=1).split())
    assert "nothing was sent" in out
    assert read_bytes("docs/sketch.png") == mine
    assert read_bytes("docs/img/methods.md/2.png") == (
        b"copy of " + sketch + b"3"
    )
    text = read()
    assert (
        "<<<<<<< here\n![Sketch](sketch.png) too\n=======\n"
        "![](img/methods.md/2.png) too\n>>>>>>> Google Docs\n" in text
    )
    start, end = text.index("<<<<<<<"), text.index(">>>>>>> Google Docs\n")
    write(text[:start] + "![Sketch](sketch.png) too\n" + text[end + 20 :])
    run("sync", PATH)
    assert hub.doc.get_shown_images()[2]["data"] == mine
    assert "already up to date" in run("sync", PATH)
    # One removed there goes from the file
    hub.doc.blocks.remove(
        next(
            b
            for b in hub.doc.blocks
            if [s.get("image") for _, s in getattr(b, "chars", [])]
            == ["kix.1"]
        )
    )
    hub.doc.revision += 1
    run("sync", PATH)
    assert "power.png" not in read()
    assert os.path.isfile("figures/power.png")
    # One can be made narrower
    make_image("docs/b.png")
    write(read() + '\n<img src="b.png" width="80">\n')
    run("sync", PATH)
    assert hub.doc.get_shown_images()[-1]["size"] == [60, 30]
    # A hub that can't take images yet says so
    write(read() + "\n![](sketch.png)\n")
    to_json = hub.doc.to_json
    monkeypatch.setattr(
        hub.doc,
        "to_json",
        lambda: {k: v for k, v in to_json().items() if k != "image_sizes"},
    )
    assert "hub can't put images" in " ".join(
        run("sync", PATH, exit_code=1).split()
    )


def test_sync_google_docs_images_slow_export(hub):
    """An image that isn't in the export yet isn't taken for an edit."""
    make_image("docs/a.png")
    run("new", "google-docs-sync", URL, PATH)
    write(read() + "\n![](a.png)\n")
    run("sync")
    new = make_image("docs/a.png", "blue")
    [image] = hub.doc.get_shown_images()
    old = image["data"]
    to_markdown = hub.doc.to_markdown
    is_late = True

    def export():
        now = image["data"]
        image["data"] = old if is_late else now
        try:
            return to_markdown()
        finally:
            image["data"] = now

    hub.doc.to_markdown = export
    run("sync")
    is_late = False
    n_calls = len(hub.calls)
    out = run("sync")
    assert "already up to date" in out and "put back" not in out
    assert ("post", "/docs/edits") not in hub.calls[n_calls:]
    assert image["data"] == new
    with open("docs/a.png", "rb") as f:
        assert f.read() == new
    assert not git("status", "--porcelain")


def test_sync_google_docs_large_images(hub):
    """Those too large for Git go in DVC."""
    subprocess.run(["dvc", "init", "-q"], check=True)
    git("commit", "-qm", "Set up DVC")
    hub.doc.blocks[1].chars.append(hub.doc.add_image(b"x" * 1_100_000))
    run("new", "google-docs-sync", URL, PATH)
    files = git("ls-files").split("\n")
    assert "docs/img/methods.md/1.png.dvc" in files
    assert "docs/img/methods.md/1.png" not in files
    assert os.path.isfile("docs/img/methods.md/1.png")
    assert not git("status", "--porcelain")
    hub.doc.get_shown_images()[0]["data"] = b"y" * 1_100_000
    hub.doc.revision += 1
    run("sync")
    with open("docs/img/methods.md/1.png", "rb") as f:
        assert f.read(9) == b"copy of y"
    assert not git("status", "--porcelain")
    # Including one that was edited here
    make_image("docs/img/methods.md/1.png")
    run("sync")
    assert "1.png.dvc" in git("show", "--stat", "HEAD")
    assert not git("status", "--porcelain")
    assert subprocess.run(["dvc", "status", "-q"]).returncode == 0


def test_new_google_docs_sync_images(hub):
    """A file that already shows the document's images keeps its own, and
    how it's written.
    """
    hub.doc.blocks[1].chars.append(hub.doc.add_image(b"old"))
    plot = make_image("plot.png")
    os.makedirs("docs")
    text = (
        hub.doc.to_markdown()
        .split("\n[image1]")[0]
        .replace("three.![][image1]", 'three.<img src="../plot.png">')
    )
    write(text)
    git("add", ".")
    git("commit", "-qm", "Write")
    run("new", "google-docs-sync", URL, PATH)
    assert read() == text.replace("Four", THREAD + "Four")
    assert not os.path.exists("docs/img")
    # Whether the document's is the same can't be told, so it's sent
    assert "edited here" in run("status", "-c", "syncs")
    assert "sent edits" in run("sync")
    assert hub.doc.get_shown_images()[0]["data"] == plot
    assert "already up to date" in run("sync")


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
        with open("calkit.yaml", "w", newline="\n") as f:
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
    # calkit.yaml keeps its LF endings, which on Windows it lost
    with open("calkit.yaml", "rb") as f:
        assert b"\r" not in f.read()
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
    hub.doc.blocks[3].chars += [(c, {}) for c in " Really."]
    hub.doc.revision += 1
    assert "edited here and in Google Docs" not in run("status")
    status = json.loads(run("status", "-c", "syncs", "--json"))["syncs"][0]
    assert (status["edited_here"], status["edited_there"]) == (True, True)
    # Which takes exporting it, but only once
    n = len(hub.calls)
    assert "edited here and in Google Docs" in run("status", "-c", "syncs")
    assert hub.calls[n:] == [("get", "")]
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


def test_status_late_time(hub):
    run("new", "google-docs-sync", URL, PATH)
    write(read().replace("One", "Won"))
    run("sync")
    assert "Won two" in hub.doc.to_markdown()
    commit = git("rev-parse", "HEAD")
    # When Google only later says when the sync edited it, that's not an edit
    # someone made there, which is only checked once
    hub.delay = 5
    n = len(hub.calls)
    assert f"{PATH} (Google Docs): up to date" in run("status", "-c", "syncs")
    assert ("get", "/export") in hub.calls[n:]
    n = len(hub.calls)
    assert f"{PATH} (Google Docs): up to date" in run("status", "-c", "syncs")
    assert hub.calls[n:] == [("get", "")]
    # Nor is there anything to commit
    hub.delay = 6
    assert "already up to date" in run("sync")
    assert git("rev-parse", "HEAD") == commit
    assert not git("status", "--porcelain")
    # An edit someone makes after that still shows
    hub.doc.blocks[3].chars += [(c, {}) for c in " Really."]
    hub.doc.revision += 1
    assert "edited in Google Docs" in run("status", "-c", "syncs")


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
        assert "being synced" in get_status()[2]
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


def test_sync_google_docs_frozen(hub):
    """What's frozen isn't sent again once the pipeline makes it again, but
    text still syncs.
    """

    def read_bytes(path):
        with open(path, "rb") as f:
            return f.read()

    with open("calkit.yaml", "a") as f:
        f.write(
            "environments:\n  _: {kind: system}\n"
            "pipeline:\n  stages:\n    plot:\n      kind: command\n"
            "      environment: _system\n"
            "      command: echo\n      outputs:\n"
            "        - {path: figures/power.png, storage: git}\n"
            "        - {path: results.json, storage: git}\n"
        )
    power = make_image("figures/power.png")
    with open("results.json", "w") as f:
        f.write('{"n": 30}')
    subprocess.run(["dvc", "init", "-q"], check=True)
    git("add", ".")
    git("commit", "-qm", "Add results")
    run("new", "google-docs-sync", URL, PATH)
    write(
        read()
        + "\nFound <!-- ckvalue results.json n -->30<!-- /ckvalue -->.\n\n"
        "![Power](../figures/power.png)\n"
    )
    run("sync", "all", "--allow-stale", PATH)
    assert "Found 30." in hub.doc.to_markdown()
    sent = git("rev-parse", "--short", "HEAD")
    revision = hub.doc.revision
    # The pipeline runs again
    newer = make_image("figures/power.png", "yellow")
    assert newer != power
    with open("results.json", "w") as f:
        f.write('{"n": 40}')
    git("commit", "-qam", "Run again")
    assert "edited here" in run("status", "-c", "syncs")
    # Frozen, there's nothing to send, though the figure is another file
    # A tag is recorded as its commit, since it can be moved
    git("tag", "sent", sent)
    # A rule from an earlier version would have Git change the copy's bytes
    with open(".gitattributes", "w") as f:
        f.write(
            "# >>> calkit generated files (managed by calkit) >>>\n"
            "/.calkit/** text eol=lf\n"
            "# <<< calkit generated files <<<\n"
        )
    out = run("freeze", PATH, "--ref", "sent")
    assert f"Froze 1 value(s) and 1 figure(s) in {PATH} at {sent}" in out
    copy_path = f".calkit/frozen/{sent}/figures/power.png"
    assert read_bytes(copy_path) == power
    assert f"<!-- ckfigure figures/power.png rev={sent} -->\n\n![Power](" in (
        read()
    )
    assert "edited here" not in run("status", "-c", "syncs")
    run("sync")
    run("update", "markdown", PATH)
    assert f"rev={sent} -->30<!-- /ckvalue -->" in read()
    assert hub.doc.revision == revision
    assert git("ls-files", copy_path) == copy_path
    assert git("check-attr", "text", copy_path).endswith(": unset")
    git("add", ".gitattributes")
    git("commit", "-qm", "Update attributes")
    assert not git("status", "--porcelain")
    # Text still goes both ways
    write(read().replace("The end.", "The very end."))
    hub.doc.blocks[1].chars += [(c, {}) for c in " More."]
    hub.doc.revision += 1
    run("sync")
    assert "One two three. More." in read()
    assert "The very end." in hub.doc.to_markdown()
    assert [i["data"] for i in hub.doc.get_shown_images()] == [power]
    # Replacing the figure there doesn't change the copy, which would no
    # longer be what it says it is
    hub.doc.get_shown_images()[0]["data"] = make_image("x.png", "green")
    os.remove("x.png")
    hub.doc.revision += 1
    assert "is being put back" in " ".join(run("sync").split())
    assert read_bytes(copy_path) == power
    assert [i["data"] for i in hub.doc.get_shown_images()] == [power]
    # The copy is Calkit's, so it's written again if it's removed, and it
    # and the path to it follow an edit to the commit it's from
    os.remove(copy_path)
    assert "values, included text, or frozen" in " ".join(
        run("update", "markdown", PATH, "--check", exit_code=1).split()
    )
    run("update", "markdown", PATH)
    assert read_bytes(copy_path) == power
    frozen = read()
    now = git("rev-parse", "--short", "HEAD~1")
    write(frozen.replace(f"power.png rev={sent}", f"power.png rev={now}"))
    run("update", "markdown", PATH)
    assert f"](../.calkit/frozen/{now}/figures/power.png)" in read()
    assert not os.path.exists(copy_path)
    copy_path = copy_path.replace(sent, now)
    assert read_bytes(copy_path) == newer
    # One edited by hand isn't what it says it is, so it's not removed
    make_image(copy_path, "purple")
    write(frozen)
    run("update", "markdown", PATH)
    assert os.path.isfile(copy_path)
    os.remove(copy_path)
    run("update", "markdown", PATH)
    assert not os.path.exists(os.path.dirname(copy_path))
    # Another document can show the same copy, which it then keeps
    shutil.copy(PATH, "docs/other.md")
    write(frozen.replace(f"power.png rev={sent}", f"power.png rev={now}"))
    run("update", "markdown", PATH)
    assert os.path.isfile(f".calkit/frozen/{sent}/figures/power.png")
    assert read_bytes(copy_path) == newer
    os.remove("docs/other.md")
    write(frozen)
    run("update", "markdown", PATH)
    assert not os.path.exists(copy_path)
    # One Git ignores would be missing for everyone else
    with open(".git/info/exclude", "a") as f:
        f.write("power.png\n")
    write(frozen.replace(f"power.png rev={sent}", f"power.png rev={now}"))
    assert "Git ignores it" in " ".join(
        run("update", "markdown", PATH, exit_code=1).split()
    )
    write(frozen)
    # Unfrozen, it's what the project has now
    assert "Unfroze 1 value(s) and 1 figure(s)" in run("unfreeze", PATH)
    assert not os.path.exists(f".calkit/frozen/{sent}")
    run("update", "markdown", PATH)
    run("sync", "all", "--allow-stale", PATH)
    assert "Found 40." in hub.doc.to_markdown()
    assert [i["data"] for i in hub.doc.get_shown_images()] == [newer]
    # Only what can be frozen is
    assert "not a commit, tag, or branch" in run(
        "freeze", PATH, "--ref", "nope", exit_code=1
    )
    assert "Only Markdown" in run("freeze", "calkit.yaml", exit_code=1)

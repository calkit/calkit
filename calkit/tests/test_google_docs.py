"""Tests for the ``google_docs`` module."""

import random
import re

import pytest

from calkit.google_docs import (
    UnsupportedEdit,
    get_requests,
    is_same_text,
    merge,
    parse,
    shorten_images,
)
from calkit.tests.fake_google_doc import FakeDoc

BLOCKS = [
    "# Methods",
    "The rotor has **three** blades \U0001f300 and a mast_height of 10 m.",
    "Loads are taken at 50 m/s.",
    "## Steps",
    "* Build the frame",
    "* Run the solver",
    "  * With ice",
    "  * Without ice",
    "* Check stresses",
    "Results are below.",
    [
        ["Case", "Speed", "Load"],
        ["Parked", "50 m/s", "**High**"],
        ["Spinning", "10 m/s", ""],
        ["Icing", "30 m/s", "Low"],
    ],
    "Closing words.",
]


def sync(doc: FakeDoc, base: str, local: str):
    """Merge a file with a document and send it, returning the file."""
    remote = doc.to_markdown()
    merged = merge(base, local, remote)
    assert not merged.n_conflicts, merged.text
    doc.update(get_requests(doc.to_json(), remote, merged.text))
    assert is_same_text(doc.to_markdown(), merged.text), (
        doc.to_markdown() + "\n=======\n" + merged.text
    )
    return merged


def test_merge():
    base = FakeDoc(BLOCKS).to_markdown()
    # Nothing changes how a file nobody edited is written
    merged = merge(base, base, base)
    assert merged.text == base
    # Including one with no newline at its end, as Google's can be
    assert merge(base[:-1], base[:-1], base[:-1]).text == base[:-1]
    # A formatter's changes aren't edits
    formatted = (
        re.sub(r"^( *)\* ", r"\1- ", base.replace("  \n", "\n"), flags=re.M)
        .replace(r"mast\_height of", "mast_height\nof")
        .replace("| :---- |", "| --- |")
    )
    assert is_same_text(base, formatted)
    assert merge(base, formatted, base).text == formatted
    assert get_requests(FakeDoc(BLOCKS).to_json(), base, formatted) == []
    # Edits to different paragraphs, items, rows, and parts of a paragraph
    local = (
        formatted.replace("three", "two")
        .replace("Run the solver", "Run the new solver")
        .replace("Loads are taken", "Loads were taken")
        .replace("| Icing | 30 m/s |", "| Icing | 35 m/s |")
    )
    remote = (
        base.replace("at 50 m/s", "at 60 m/s")
        .replace("Check stresses", "Check all stresses")
        .replace("Icing | 30 m/s | Low", "Icing | 30 m/s | Medium")
        .replace("Closing words.", "Closing words.\n\nOne more.")
    )
    merged = merge(base, local, remote)
    assert not merged.n_conflicts
    assert "**two** blades" in merged.text
    assert "- Run the new solver" in merged.text
    assert "Loads were taken at 60 m/s." in merged.text
    assert "| Icing | 35 m/s | Medium |" in merged.text
    assert "* Check all stresses" in merged.text
    assert merged.text.rstrip().endswith("Closing words.\n\nOne more.")
    # The same edit in both is one edit
    both = base.replace("50 m/s.", "55 m/s.")
    assert merge(base, both, both).text == both
    # Different edits to the same words conflict, as does removing what the
    # other edited
    merged = merge(
        base,
        base.replace("at 50 m/s", "at 40 m/s"),
        base.replace("at 50 m/s", "at 60 m/s"),
    )
    assert merged.n_conflicts == 1
    assert (
        "<<<<<<< here\nLoads are taken at 40 m/s.\n=======\n"
        "Loads are taken at 60 m/s.\n>>>>>>> Google Docs\n" in merged.text
    )
    merged = merge(
        base,
        base.replace("Loads are taken at 50 m/s.\n\n", ""),
        base.replace("at 50 m/s", "at 60 m/s"),
    )
    assert merged.n_conflicts == 1


def test_merge_hidden():
    """What the document can't show stays in the file."""
    base = "The RMS is 0.29 over 401 samples.\n\n![Setup](img/setup.png)\n"
    marker = "<!-- calkit google-drawings-export https://x.test/edit -->"
    local = (
        "The RMS is <!-- ckvalue r.json rms .2f -->0.29<!-- /ckvalue --> "
        f"over 401 samples.\n\n{marker}\n\n![Setup](img/setup.png)\n"
    )
    assert is_same_text(base, local)
    assert merge(base, local, base).text == local
    # An edit beside a value the pipeline fills in leaves its markers
    merged = merge(base, local, base.replace("over", "across"))
    assert merged.text == local.replace("over", "across")
    assert not merged.warnings
    # One to the value itself is put back, and said
    merged = merge(base, local, base.replace("0.29", "0.35"))
    assert merged.text == local
    assert "0.29, which the pipeline fills in, was" in merged.warnings[0]
    # As is one to a value the pipeline has changed since
    newer = local.replace("0.29", "0.31")
    merged = merge(base, newer, base.replace("0.29", "0.35"))
    assert merged.text == newer
    assert not merged.n_conflicts
    # A comment above something removed stays
    merged = merge(base, local, base.split("\n\n")[0] + "\n")
    assert marker in merged.text
    assert "setup.png" not in merged.text


def test_merge_comments():
    def thread(id_, *messages, extra=""):
        lines = [f"<!-- COMMENT id={id_}{extra}"]
        for author, text in messages:
            lines += [f"  {author} (2026-12-22 10:00):", f"    {text}"]
        return "\n".join([*lines, "-->"]) + "\n"

    first, table = "First.\n\n", "| A | B |\n| --- | --- |\n| 1 | 2 |\n"
    ian = ("Ian", "Why?")
    base = thread("a", ian) + first + thread("b", ian) + table
    assert merge(base, base, base).text == base
    # One resolved and removed there goes, one added there comes, above the
    # whole table, and a reply there is added
    remote = (
        thread("a", ian, ("Pete", "Because."))
        + first
        + thread("c", ("Ian", "New"))
        + table
    )
    local = base.replace("First.", "First one.").replace("| 1 |", "| 3 |")
    merged = merge(base, local, remote)
    assert merged.text == remote.replace("First.", "First one.").replace(
        "| 1 |", "| 3 |"
    )
    assert merged.n_unsent_comments == 0
    # What's only here stays, and is counted, since it isn't sent
    local = (
        thread("a", ian, ("Pete", "Here."), extra=" issue=https://x.test/1")
        + first
        + thread("d", ("Pete", "Mine"))
        + table
    )
    merged = merge(base, local, remote)
    assert merged.n_unsent_comments == 2
    for text in ["Because.", "Here.", "Mine", "New", "x.test/1"]:
        assert text in merged.text
    # Without comments, the document's are left out and the file's kept
    merged = merge(first, thread("d", ian) + first, first, comments=False)
    assert merged.text == thread("d", ian) + first


def test_get_requests():
    doc = FakeDoc(BLOCKS)
    base = doc.to_markdown()
    # Every kind of edit at once, with one made in the document meanwhile
    local = (
        base.replace("**three** blades", "**two** *wide* blades")
        .replace("Loads are taken at 50 m/s.\n\n", "")
        .replace("## Steps", "### The steps\n\nIn order:")
        .replace("* Run the solver", "* Mesh it\n* Run [it](https://x.test)")
        .replace("  * Without ice  \n", "")
        .replace("| Spinning | 10 m/s |  |\n", "")
        .replace(
            "| Icing | 30 m/s | Low |",
            "| Icing | 35 m/s | Low |\n| Gust | 70 m/s | **Max** |",
        )
        .replace("Closing words.", "1. One\n   1. Nested\n2. Two\n\nThe end.")
    )
    doc.blocks[9].chars += [(c, {}) for c in " See them."]
    sync(doc, base, local)
    markdown = doc.to_markdown()
    assert "**two** *wide* blades \U0001f300 and a mast" in markdown
    assert "Results are below. See them." in markdown
    assert "[it](https://x.test)" in markdown
    assert "| Gust | 70 m/s | **Max** |" in markdown
    assert "1. One  \n   1. Nested  \n1. Two" in markdown
    # Only the words that changed are touched
    doc = FakeDoc(["One two three.", "Four."])
    requests = get_requests(
        doc.to_json(), doc.to_markdown(), "One too three.\n\nFour.\n"
    )
    assert requests[:3] == [
        {"insertText": {"location": {"index": 6}, "text": "too"}},
        {"deleteContentRange": {"range": {"startIndex": 9, "endIndex": 11}}},
        {"deleteContentRange": {"range": {"startIndex": 5, "endIndex": 6}}},
    ]
    assert len(requests) == 4
    # The first, last, and all of what's in a document
    for local in ["Four.\n", "One two three.\n", "New.\n\nOne two three.\n"]:
        doc = FakeDoc(["One two three.", "Four."])
        sync(doc, doc.to_markdown(), local)
    # A whole table
    doc = FakeDoc(BLOCKS)
    lines = base.split("\n")
    sync(doc, base, "\n".join(ln for ln in lines if not ln.startswith("|")))


def test_get_requests_unsupported():
    doc = FakeDoc(BLOCKS)
    base = doc.to_markdown()
    for old, new, problem in [
        ("Closing words.", "```\ncode\n```", "code, HTML"),
        ("Closing words.", "| a | b |\n| - | - |\n| 1 | 2 |", "new tables"),
        ("Closing words.", "Closing words.\n\n![x](y.png)", "images"),
        ("  * With ice", "* With ice", "nesting"),
        ("Closing words.", "Closing words.\n\n> Quote", "quotes"),
    ]:
        with pytest.raises(UnsupportedEdit, match=problem) as e:
            get_requests(doc.to_json(), base, base.replace(old, new))
        assert "line " in str(e.value) or "removed" in str(e.value)
    # Every problem is said, by its line in the file with its comments
    local = (
        "<!-- COMMENT id=a\n  Ian:\n    Hm\n-->\n"
        + base.replace("Closing words.", "![x](y.png)")
    ).replace("  * With ice", "* With ice")
    with pytest.raises(UnsupportedEdit) as e:
        get_requests(doc.to_json(), base, local)
    assert len(e.value.problems) >= 2
    n = local.split("\n").index("* With ice  ") + 1
    assert any(p.startswith(f"line {n} (") for p in e.value.problems)
    # Someone's suggestion isn't edited over, but the rest can be
    doc.blocks[1].suggested = True
    with pytest.raises(UnsupportedEdit, match="suggestions waiting"):
        get_requests(doc.to_json(), base, base.replace("three", "two"))
    assert get_requests(doc.to_json(), base, base.replace("Loads", "Forces"))


@pytest.mark.parametrize("seed", range(4))
def test_random_edits(seed):
    """Whatever is edited on either side, both end up the same."""
    rng = random.Random(seed)
    words = "alpha beta **gamma** delta 3.5 m/s \U0001f600 end".split()

    def edit(markdown: str) -> str:
        lines = markdown.split("\n")
        for _ in range(rng.randint(1, 4)):
            n = rng.choice(
                [
                    i
                    for i, ln in enumerate(lines)
                    if ln.strip() and ":--" not in ln
                ]
            )
            line, new = lines[n], " ".join(rng.sample(words, 3))
            action = rng.random()
            if line.startswith("|"):
                cells = line.strip("| ").split(" | ")
                cells = (cells + ["", ""])[:3]
                cells[rng.randrange(3)] = new
                row = "| " + " | ".join(cells) + " |"
                if action < 0.5 or ":--" in lines[n + 1]:
                    lines[n] = row
                elif action < 0.8:
                    lines.insert(n + 1, row)
                else:
                    del lines[n]
            elif line.lstrip().startswith("* "):
                indent = line[: len(line) - len(line.lstrip())]
                if action < 0.5:
                    lines[n] = f"{line.rstrip()} {new}"
                elif action < 0.8:
                    lines.insert(n, f"{indent}* {new}")
                elif line.startswith("* ") and not lines[n + 1].startswith(
                    " "
                ):
                    del lines[n]
            elif action < 0.4:
                lines[n] = f"{line} {new}"
            elif action < 0.8:
                lines[n + 1 : n + 1] = ["", f"New {new}", ""]
            elif not line.startswith("#"):
                del lines[n]
        return "\n".join(lines)

    n_merged = 0
    for _ in range(40):
        doc = FakeDoc(BLOCKS)
        base = doc.to_markdown()
        # One side's edits, applied to the document
        doc.update(get_requests(doc.to_json(), base, edit(base)))
        remote, local = doc.to_markdown(), edit(base)
        merged = merge(base, local, remote)
        if merged.n_conflicts:
            continue
        n_merged += 1
        try:
            sync(doc, base, local)
        except UnsupportedEdit:
            n_merged -= 1
            continue
        # And once they match, there's nothing left to do
        remote = doc.to_markdown()
        again = merge(remote, merged.text, remote)
        assert again.text == merged.text
        assert get_requests(doc.to_json(), remote, again.text) == []
    assert n_merged > 15


def test_shorten_images():
    markdown = "![][image1]\n\n[image1]: <data:image/png;base64,AAAA>\n"
    short = shorten_images(markdown)
    assert "AAAA" not in short and "sha256" in short
    # Told apart without what they are
    other = shorten_images(markdown.replace("AAAA", "BBBB"))
    assert short != other
    assert parse(markdown).units[0].text == "\ufffc"


def test_client(monkeypatch):
    """What's asked of the Docs API, and what's refused."""
    from types import SimpleNamespace

    from calkit.google import Client, GoogleError

    client = Client("token")
    revision = "r1"
    posted = []

    def respond(status_code, body):
        return SimpleNamespace(
            ok=status_code < 400, status_code=status_code, json=lambda: body
        )

    def get(url, params, timeout):
        if "docs.googleapis" not in url:
            return respond(
                200,
                {
                    "id": "d",
                    "name": "Doc",
                    "mimeType": "application/vnd.google-apps.document",
                    "modifiedTime": "t1",
                },
            )
        assert params["suggestionsViewMode"] == "SUGGESTIONS_INLINE"
        tab = {"documentTab": {"body": {"content": [1]}}}
        return respond(
            200, {"revisionId": revision, "tabs": [{**tab, "childTabs": [1]}]}
        )

    def post(url, json, timeout):
        posted.append(json)
        ok = json["writeControl"]["requiredRevisionId"] == revision
        return respond(200 if ok and json["requests"] else 400, {})

    monkeypatch.setattr(client.http, "get", get)
    monkeypatch.setattr(client.http, "post", post)
    assert client.get_document("d") == {
        "revision_id": "r1",
        "n_tabs": 2,
        "body": {"content": [1]},
    }
    edits = [{"insertText": {}}]
    assert client.edit_document("d", edits, "r1")["modified_time"] == "t1"
    # Someone else's edit is told apart from a mistake
    for requests, revision_id, status_code in [
        (edits, "r0", 409),
        ([], "r1", 400),
    ]:
        with pytest.raises(GoogleError) as e:
            client.edit_document("d", requests, revision_id)
        assert e.value.status_code == status_code
    # Only what a sync needs is let through
    n = len(posted)
    for request in [{"insertInlineImage": {}}, {}, {"insertText": 1, "x": 2}]:
        with pytest.raises(GoogleError, match="Only a document"):
            client.edit_document("d", [request], "r1")
    assert len(posted) == n

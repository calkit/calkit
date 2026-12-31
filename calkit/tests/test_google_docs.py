"""Tests for the ``google_docs`` module."""

import random
import re

import pytest

from calkit.google_docs import (
    ImageEditor,
    UnsupportedEdit,
    get_image_widths,
    get_images,
    get_requests,
    is_same_text,
    match_images,
    merge,
    name_images,
    take_images,
)
from calkit.tests.fake_google_doc import FakeDoc, Para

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


def export(doc: FakeDoc) -> str:
    """A document's export, with each image named for its data."""
    names = [im["data"].decode() for im in doc.get_shown_images()]
    return name_images(take_images(doc.to_markdown())[0], names)


def get_size(name: str) -> tuple[float, float]:
    if name.endswith(".svg"):
        raise ValueError("Google Docs can't show SVG")
    return (200, 100) if "wide" in name else (100, 100)


def sync(doc: FakeDoc, base: str, local: str):
    """Merge a file with a document and send it, returning the file."""
    remote = export(doc)
    merged = merge(base, local, remote)
    assert not merged.n_conflicts, merged.text
    document = doc.to_json()
    images = ImageEditor(get_size, sizes=document["image_sizes"])
    doc.update(
        get_requests(document, remote, merged.text, images),
        images={n: n.encode() for n in get_images(merged.text)},
    )
    assert is_same_text(export(doc), merged.text), (
        export(doc) + "\n=======\n" + merged.text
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
    assert "- Check all stresses" in merged.text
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


@pytest.mark.parametrize(
    "local, old, new, expected",
    [
        # A sub-bullet added under a number, with one under a bullet above
        (
            "- A.\n  - a.\n\nText.\n\n1. One.\n2. Two.",
            "1. One.",
            "1. One.\n   * New.",
            "1. One.\n   - New.\n2. Two.",
        ),
        # Under one that's numbered with more digits
        (
            "9. Nine.\n   - a.\n10. Ten.\n11. More.",
            "10. Ten.",
            "10. Ten.\n    * New.",
            "10. Ten.\n    - New.\n11. More.",
        ),
        # The first that's nested and numbered taken out, after which one
        # that starts at 2 would be joined with the one it's in
        (
            "- A.\n  1. One.\n  2. Two.\n  3. Three.",
            "  1. One.\n  2. Two.\n  3. Three.",
            "  1. Two.\n  2. Three.",
            "- A.\n  1. Two.\n  3. Three.",
        ),
        # A bullet with others in it made a number
        (
            "- A.\n  - a.\n    - deep.\n  - b.",
            "- A.\n  - a.\n    - deep.\n  - b.",
            "1. A.\n   * a.\n     * deep.\n   * b.",
            "1. A.\n   - a.\n     - deep.\n   - b.",
        ),
    ],
)
def test_merge_nested(local, old, new, expected):
    """Items stay in the ones they're in, however each version marks them."""
    local = f"Before.\n\n{local}\n\nAfter.\n"
    assert old in local
    remote = local.replace(old, new, 1)
    merged = merge(local, local, remote)
    assert merged.garbled is None
    assert is_same_text(merged.text, remote)
    assert expected in re.sub(r" +$", "", merged.text, flags=re.M)
    # With something else edited here
    merged = merge(local, local.replace("After", "Later"), remote)
    assert merged.garbled is None
    assert is_same_text(merged.text, remote.replace("After", "Later"))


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


def test_get_requests_like_google():
    """What Google does that its reference doesn't say, as found by trying
    each in a real document.
    """
    # New items that are all nested, beside one like those already there
    doc = FakeDoc(["Intro.", "* One", "* Two", "End."])
    base = doc.to_markdown()
    nested = "* One\n  * A **b**\n  * C `d`\n* E *f*\n* Two"
    sync(doc, base, base.replace("* One  \n* Two", nested))
    assert "* One  \n  * A **b**  \n  * C `d`  \n* E *f*" in doc.to_markdown()
    # Ones already there change in place, so their comments stay
    base = doc.to_markdown()
    local = (
        base.replace("  * C `d`", "* C `d`")
        .replace("* E *f*", "  * E *f*")
        .replace("* Two", "1. Two")
        .replace("End.", "* End.")
    )
    requests = get_requests(doc.to_json(), base, local)
    sync(doc, base, local)
    texts = [r["insertText"]["text"] for r in requests if "insertText" in r]
    assert set(texts) <= {"\t", "-\n"}
    # Items start from the level of the one above, so one that isn't nested
    # after one that is, and one that's less so, need those above put in again
    doc = FakeDoc(["1. A", "  1. B", "    1. C", "1. D"])
    base = doc.to_markdown()
    sync(doc, base, base.replace("      1. C", "1. New\n1. C"))
    sync(doc, doc.to_markdown(), base.replace("      1. C", "   1. C"))
    assert [b.bullet for b in doc.blocks] == [
        (0, True),
        (1, True),
        (1, True),
        (0, True),
    ]
    # One indented with a tab
    doc = FakeDoc(["* One", "\tTwo **three**", "End."])
    base = doc.to_markdown().replace("\t", "")
    local = base.replace("\n\nTwo **three**", "\n  * Two *new* **three**")
    doc.update(get_requests(doc.to_json(), base, local))
    assert is_same_text(doc.to_markdown(), local)
    # Paragraphs with no space between them are exported as one, so new ones
    # get some, as do those that end up together
    blocks = ["One.", "Two.", "", "Three.", "## Four", "Five."]
    doc = FakeDoc(blocks, spaced=False)
    base = doc.to_markdown()
    assert base.startswith("One.  \nTwo.\n\nThree.\n")
    local = base.replace("Three.", "New.\n\nThree.\n\nNewer.\n\nLast.")
    sync(doc, base, local.replace("## Four", "Four."))
    assert "New.\n\nThree.\n\nNewer.\n\nLast.\n\nFour.\n\nFive." in (
        doc.to_markdown()
    )
    doc = FakeDoc(blocks, spaced=False)
    sync(doc, base, base.replace("## Four\n\n", ""))
    # One can be edited, added to, or taken apart
    for new in ["One.  \nToo.", "One.  \nTwo.\n\nNew.", "One.\n\nTwo."]:
        doc = FakeDoc(blocks, spaced=False)
        sync(doc, base, base.replace("One.  \nTwo.", new))
    # Those in a document that has space already don't
    doc = FakeDoc(["One.", "Two."])
    requests = get_requests(
        doc.to_json(), doc.to_markdown(), "One.\n\nNew.\n\nTwo.\n"
    )
    assert "spaceAbove" not in str(requests)


def link(doc, block, text, link):
    """Link some of a paragraph's text in a document."""
    p = doc.blocks[block]
    at = "".join(c for c, _ in p.chars).index(text)
    for n in range(at, at + len(text)):
        p.chars[n][1]["link"] = link


def test_get_requests_beside_changed():
    # New paragraphs above one that's made another kind, or taken out, which
    # is all there is for them to go beside
    for block, changed in [
        ("One **two**.", "# One **two**."),
        ("One **two**.", "* One **two**."),
        ("## One **two**.", "One **two**."),
        ("## One", "### One"),
        ("* One **two**.", "One **two**."),
        ("* One", "1. One"),
    ]:
        for new in ["New *one*.", "# New", "* New **one**"]:
            for above in [[], [[["a", "b"], ["c", "d"]]]]:
                doc = FakeDoc([*above, block, "End."])
                base = doc.to_markdown()
                sync(doc, base, base.replace(block, f"{new}\n\n{changed}"))


def test_get_requests_symbols():
    # Paragraphs of only symbols, joined with others or not
    for blocks in [
        ["One.", "\u2192"],
        ["\u2192", "One."],
        ["\u2192", "\u2193"],
    ]:
        for edits in [("One", "Two"), ("\u2192", "\u2190"), ("\u2192", "")]:
            doc = FakeDoc([*blocks, "", "End."], spaced=False)
            base = doc.to_markdown()
            sync(doc, base, base.replace(*edits))
        doc = FakeDoc([*blocks, "", "End."], spaced=False)
        sync(doc, doc.to_markdown(), "End.\n")
        assert len([b for b in doc.blocks if b.chars]) == 1
    # What isn't exported, e.g., a page break, isn't taken for one, nor is a
    # line for another
    doc = FakeDoc(["One.", "", "\u2192", "", "\u2193", "End."])
    doc.blocks[1].chars = [("\f", {"break": True})]
    doc.blocks[3].chars = [("-", {"rule": True})]
    base = doc.to_markdown()
    assert "---" in base
    sync(doc, base, base.replace("\u2192\n\n", "").replace("\u2193", "New"))
    styles = [s for b in doc.blocks for _, s in b.chars if s]
    assert styles == [{"break": True}, {"rule": True}]


def test_get_requests_links():
    url, other = {"url": "https://a.test"}, {"url": "https://b.test"}
    # Changing part of one leaves the rest
    for new in [
        "[One](https://a.test) two [three](https://b.test).",
        "[One](https://b.test) [two three](https://a.test).",
        "[One](https://a.test) new [two three](https://a.test).",
        "One [two](https://a.test) **three**.",
        "[One 2](https://b.test)[ three](https://a.test).",
    ]:
        doc = FakeDoc(["One two three.", "End."])
        link(doc, 0, "One two three", url)
        sync(doc, doc.to_markdown(), f"{new}\n\nEnd.\n")
    # New text beside one isn't in it
    doc = FakeDoc(["One", "End."])
    link(doc, 0, "One", url)
    base = doc.to_markdown()
    sync(doc, base, base.replace("End", "New [x](https://b.test)\n\nEnd"))
    assert doc.blocks[1].chars[0][1].get("link") is None
    assert doc.blocks[1].chars[-1][1]["link"] == other
    # One to a heading stays that when it's styled
    doc = FakeDoc(["See the methods.", "End."])
    heading = {"headingId": "h.1"}
    link(doc, 0, "the methods", heading)
    base = doc.to_markdown()
    sync(doc, base, base.replace("the methods", "the **methods**"))
    assert doc.blocks[0].chars[-2][1] == {"bold": True, "link": heading}
    # A linked image that's replaced with one of another shape
    doc = FakeDoc(["See", "End."])
    doc.blocks[0].chars.append(doc.add_image(b"a_wide.png", (50, 100)))
    doc.blocks[0].chars[-1][1]["link"] = url
    text = export(doc)
    size = {i: im["size"] for i, im in doc.images.items()}
    images = ImageEditor(get_size, changed=["a_wide.png"], sizes=size)
    doc.update(
        get_requests(doc.to_json(), text, text, images),
        images={"a_wide.png": b"new"},
    )
    (shown,) = doc.get_shown_images()
    assert shown["data"] == b"new"
    assert doc.blocks[0].chars[-1][1]["link"] == url


def test_get_requests_unsupported():
    doc = FakeDoc(BLOCKS)
    base = doc.to_markdown()
    for old, new, problem in [
        ("Closing words.", "```\ncode\n```", "code, HTML"),
        ("Closing words.", "| a | b |\n| - | - |\n| 1 | 2 |", "new tables"),
        ("Closing words.", "Closing words.\n\n![x](y.svg)", "show SVG"),
        ("Closing words.", "Closing words.\n\n> Quote", "quotes"),
        ("Closing words.", "H<sub>2</sub>O", "HTML"),
        ("Closing words.", "Closing words.[^1]\n\n[^1]: Note", "footnotes"),
        ("* Check stresses", "* [ ] Check stresses", "checklist"),
        ("Closing words.", "Closing \ue000 words.", "character"),
    ]:
        with pytest.raises(UnsupportedEdit, match=problem) as e:
            get_requests(
                doc.to_json(),
                base,
                base.replace(old, new),
                ImageEditor(get_size),
            )
        assert "line " in str(e.value) or "removed" in str(e.value)
    # Every problem is said, by its line in the file with its comments
    local = (
        "<!-- COMMENT id=a\n  Ian:\n    Hm\n-->\n"
        + base.replace("Closing words.", "![x](y.png)")
    ).replace("Results are below.", "```\ncode\n```")
    with pytest.raises(UnsupportedEdit) as e:
        get_requests(doc.to_json(), base, local)
    assert len(e.value.problems) >= 2
    n = local.split("\n").index("```") + 1
    assert any(p.startswith(f"line {n} (") for p in e.value.problems)
    # Someone's suggestion isn't edited over, but the rest can be
    doc.blocks[1].suggested = True
    with pytest.raises(UnsupportedEdit, match="suggestions waiting"):
        get_requests(doc.to_json(), base, base.replace("three", "two"))
    assert get_requests(doc.to_json(), base, base.replace("Loads", "Forces"))
    # Rows that share a cell can be edited, but not taken out or added to,
    # since that'd take out all of them
    doc = FakeDoc(BLOCKS)
    doc.blocks[10].merged[1, 0] = 2
    sync(doc, base, base.replace("10 m/s |", "12 m/s |"))
    base = doc.to_markdown()
    row = "| Spinning | 12 m/s |  |\n"
    for new in ["", f"{row}| New | 1 | 2 |\n"]:
        with pytest.raises(UnsupportedEdit, match="merged"):
            get_requests(doc.to_json(), base, base.replace(row, new))
    # A matched paragraph with a single line break doesn't blame Shift+Enter
    # for an unrelated missing paragraph
    doc = FakeDoc(["Note:\x0bSee section 2 for results.", "End."])
    remote = doc.to_markdown() + "\nresults.\n"
    with pytest.raises(UnsupportedEdit, match="couldn't be found"):
        get_requests(
            doc.to_json(), remote, remote.replace("\nresults.\n", "\n")
        )


@pytest.mark.parametrize("seed", range(6))
def test_random_edits(seed):
    """Whatever is edited on either side, both end up the same."""
    rng = random.Random(seed)
    words = (
        "alpha *beta* **gamma** `delta` 3.5 m/s \U0001f600 end ![](a.png) "
        "![](b_wide.png) [link](https://x.test) \u2192"
    ).split()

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
                elif action < 0.6 and n and lines[n - 1].strip():
                    # Nested under the one above, or no longer
                    lines[n] = line.lstrip() if indent else f"  {line}"
                elif action < 0.65 and not indent:
                    lines[n] = f"1. {line[2:]}"
                elif action < 0.8:
                    lines.insert(n, f"{indent}* {new}")
                elif action < 0.9:
                    lines.insert(n + 1, f"{indent}  * {new}")
                elif line.startswith("* ") and not lines[n + 1].startswith(
                    " "
                ):
                    del lines[n]
            elif action < 0.4:
                lines[n] = f"{line} {new}"
            elif action < 0.45 and not line.startswith(("#", "1")):
                lines[n : n + 1] = ["", f"* {line}", ""]
            elif action < 0.8:
                lines[n + 1 : n + 1] = ["", f"New {new}", ""]
            elif not line.startswith("#"):
                del lines[n]
        return "\n".join(lines)

    n_merged = 0
    for _ in range(40):
        doc = FakeDoc(BLOCKS, spaced=seed % 2 == 0)
        doc.blocks[9].chars.insert(3, doc.add_image(b"c.png"))
        doc.blocks.insert(2, Para([doc.add_image(b"d.png")]))
        doc.blocks.insert(3, Para([("\f", {"break": True})]))
        doc.blocks.insert(4, Para([("\u2192", {})]))
        link(doc, 1, "blades", {"url": "https://a.test"})
        base = export(doc)
        # One side's edits, applied to the document
        try:
            sync(doc, base, edit(base))
        except UnsupportedEdit:
            continue
        remote, local = export(doc), edit(base)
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
        remote = export(doc)
        again = merge(remote, merged.text, remote)
        assert again.text == merged.text
        assert get_requests(doc.to_json(), remote, again.text) == []
    assert n_merged > 15


@pytest.mark.parametrize("edited_here", [False, True])
def test_random_edits_keep_other_text(edited_here):
    """Text in a document that wasn't changed in the file is never taken out,
    even to be put back the same, since that detaches the comments on it.

    ``test_random_edits`` can't tell, since a document that's garbled still
    matches a file that's garbled the same way. Every kind of block is made
    every other here, e.g., a list's items made paragraphs, which used to be
    joined into one.
    """
    kinds = [
        ("NORMAL_TEXT", None),
        ("NORMAL_TEXT", (0, False)),
        ("NORMAL_TEXT", (0, True)),
        ("HEADING_2", None),
    ]
    lines = [
        "Before the list:",
        "- **First:** One two.",
        "- **Second:** Three four.",
        "- **Third:** Five six.",
        "After it.",
        "## Steps",
        "1. Seven eight.",
        "1. Nine ten.",
        "The end.",
    ]
    for seed in range(150):
        rng = random.Random(seed)
        doc = FakeDoc(lines)
        base = re.sub(r" +$", "", doc.to_markdown(), flags=re.M)
        local, here = base, None
        if edited_here:
            here = rng.choice(doc.blocks)
            last = "".join(c for c, _ in here.chars).split()[-1]
            action = rng.random()
            if action < 0.5:
                local = base.replace(last, f"{last} Changed here.")
            elif action < 0.75:
                local = base.replace(last, f"{last}\n\nNew here.\n\n")
            else:
                local = re.sub(rf"\n.*{re.escape(last)}\n", "\n", base)
        others = [b for b in doc.blocks if b is not here]
        for _ in range(rng.randint(1, 3)):
            block = rng.choice(others)
            n = doc.blocks.index(block)
            action = rng.random()
            if action < 0.4:
                block.named, block.bullet = rng.choice(kinds)
            elif action < 0.7:
                named, bullet = rng.choice(kinds)
                for b in doc.blocks[n : n + rng.randint(2, 5)]:
                    if b is not here:
                        b.named, b.bullet = named, bullet
            elif action < 0.85:
                block.chars += [(c, {}) for c in " Added there."]
            else:
                doc.blocks.insert(n, Para([(c, {}) for c in "New there."]))
        # Each character is marked, as one in a comment's range is
        marks = {}
        for block in doc.blocks:
            for i, (c, style) in enumerate(block.chars):
                block.chars[i] = (c, {**style, "mark": len(marks)})
                marks[len(marks)] = block
        remote = doc.to_markdown()
        merged = merge(base, local, remote)
        assert not merged.n_conflicts, (seed, merged.text)
        if not edited_here:
            assert is_same_text(merged.text, remote), (seed, merged.text)
        sync(doc, base, local)
        left = {s.get("mark") for b in doc.blocks for _, s in b.chars}
        lost = [m for m, b in marks.items() if b is not here and m not in left]
        assert not lost, (seed, remote, merged.text)


def test_match_images():
    def markdown(*data):
        lines = [f"Text {i}.\n\n![][image{i}]\n" for i in range(len(data))]
        lines += [
            f"\n[image{i}]: <data:image/png;base64,{d}>\n"
            for i, d in enumerate(data)
        ]
        return "\n".join(lines)

    exported, images = take_images(markdown("AAAA", "BBBB", "AAAA"))
    a, b, a2 = get_images(exported)
    assert a == a2 != b
    assert set(images) == {a, b}
    assert images[a].data == b"\0\0\0" and images[a].mime_type == "image/png"
    assert "AAAA" not in exported and exported.endswith(")\n")
    # One that isn't data is left alone
    linked = "![][x]\n\n[x]: y.png\n"
    assert take_images(linked) == (linked, {})
    # Each is told by what it was before, in order if several are the same
    names = ["fig/a 1.png", "b.png", "c.png"]
    base = name_images(exported, names)
    assert "![](<fig/a 1.png>)" in base and get_images(base) == names
    known = {"fig/a 1.png": [a], "b.png": [b], "c.png": [a]}
    assert match_images(exported, base, known) == [(n, True) for n in names]
    # A new version is in the same place, and a new one isn't
    exported, _ = take_images(markdown("AAAA", "CCCC", "AAAA"))
    assert match_images(exported, base, known)[1] == ("b.png", False)
    exported = exported.replace("Text 0.", f"Text 0. ![]({b[:-1]}0)")
    matches = match_images(exported, base, known)
    assert matches == [
        (None, False),
        ("fig/a 1.png", True),
        ("b.png", False),
        ("c.png", True),
    ]


def test_images():
    doc = FakeDoc(["Setup:", "See it.", [["Case", "Plot"], ["One", ""]]])
    base = export(doc)
    # Alone, in text, in a table, as HTML, and beside a page break, which
    # isn't exported
    local = (
        base.replace("Setup:", "Setup:\n\n![A rotor](./fig/a.png)")
        .replace("See it.", "See ![](wide.png) it.")
        .replace("| One |  |", "| One | ![](b.png) |\n| Two | ![](a.png) x |")
        + '\n<img src="fig/c.png" width="400">\n'
    )
    sync(doc, base, local)
    shown = [im["data"].decode() for im in doc.get_shown_images()]
    assert shown == ["fig/a.png", "wide.png", "b.png", "a.png", "fig/c.png"]
    assert doc.get_shown_images()[1]["size"] == [200, 100]
    # How the file shows them stays when the document's text is edited
    base = export(doc)
    doc.blocks[2].chars += [(c, {}) for c in " Now."]
    remote = export(doc)
    merged = merge(base, local, remote)
    assert "See ![](wide.png) it. Now." in merged.text
    assert "![A rotor](./fig/a.png)" in merged.text
    assert '<img src="fig/c.png" width="400">' in merged.text
    # One whose file changed is replaced where it is if it's the same shape,
    # and otherwise put in again as wide as it was
    document = doc.to_json()
    images = doc.get_shown_images()
    ids = {im["data"].decode(): i for i, im in doc.images.items()}
    images[0]["size"] = [50, 50]
    images[1]["size"] = [60, 60]
    editor = ImageEditor(
        get_size,
        changed={"fig/a.png", "wide.png"},
        sizes=doc.to_json()["image_sizes"],
    )
    requests = get_requests(document, remote, merged.text, editor)
    kinds = [next(iter(r)) for r in requests]
    assert sorted(kinds) == [
        "deleteContentRange",
        "insertInlineImage",
        "replaceImage",
    ]
    assert requests[kinds.index("replaceImage")]["replaceImage"] == {
        "imageObjectId": ids["fig/a.png"],
        "uri": "fig/a.png",
        "imageReplaceMethod": "CENTER_CROP",
    }
    size = requests[kinds.index("insertInlineImage")]["insertInlineImage"][
        "objectSize"
    ]
    assert size["width"] == {"magnitude": 60, "unit": "PT"}
    assert size["height"] == {"magnitude": 30, "unit": "PT"}
    doc.update(
        requests,
        images={"fig/a.png": b"fig/a.png", "wide.png": b"wide.png"},
    )
    assert is_same_text(export(doc), merged.text)
    # A file can say how wide a new one is
    assert get_image_widths(
        '![](a.png) <img width="400" src="./b.png"> <img src="c.png" '
        'width=100px/> <img src="d.png" width="50%">'
    ) == {"b.png": 300, "c.png": 75}
    # A large one is made to fit
    editor = ImageEditor(lambda name: (900, 300), text_width=468)
    insert = editor.insert(1, "x.png")["insertInlineImage"]
    assert insert["objectSize"]["width"]["magnitude"] == 468
    assert insert["objectSize"]["height"]["magnitude"] == 156
    # Moving, swapping, and removing them
    base = export(doc)
    sync(doc, base, base.replace("wide.png", "b.png", 1))
    base = export(doc)
    sync(doc, base, base.replace("![](fig/a.png)\n\n", ""))
    assert "fig/a.png" not in export(doc)
    # Which to keep is a conflict if both sides changed one
    base = "One.\n\n![](a.png)\n"
    remote = base.replace("a.png", "img/x.md/1.png")
    assert merge(base, base, remote).text == remote
    merged = merge(base, base, remote, clashing_images={"img/x.md/1.png"})
    assert merged.n_conflicts == 1
    assert "![](a.png)\n=======\n![](img/x.md/1.png)" in merged.text


def test_merge_ckfigures():
    """The comments around a frozen figure stay with it, or go when it does,
    whatever's done to it in the document.
    """
    from calkit.markdown import get_frozen_figures

    def freeze(name, end="\n\n<!-- /ckfigure -->"):
        return (
            f"<!-- ckfigure {name}.png rev=1a2b3c4 -->\n\n"
            f"![{name}](.calkit/frozen/1a2b3c4/{name}.png){end}"
        )

    a, b = freeze("a"), freeze("b", "<!-- /ckfigure -->  \n*Figure 2.*")
    local = f"One.\n\n{a}\n\nTwo.\n\n{b}\n\nThree.\n"
    shown_a = "![](.calkit/frozen/1a2b3c4/a.png)"
    shown_b = "![](.calkit/frozen/1a2b3c4/b.png)  \n*Figure 2.*"
    base = f"One.\n\n{shown_a}\n\nTwo.\n\n{shown_b}\n\nThree.\n"
    cases = {
        # Nothing changed
        base: local,
        # Text added on either side
        base.replace(shown_a, f"Above.\n\n{shown_a}\n\nBelow."): (
            local.replace(a, f"Above.\n\n{a}\n\nBelow.")
        ),
        # A caption edited
        base.replace("Figure 2", "Figure 2, new"): (
            local.replace("Figure 2", "Figure 2, new")
        ),
        # One deleted
        base.replace(f"{shown_a}\n\n", ""): local.replace(f"{a}\n\n", ""),
        base.replace(f"{shown_b}\n\n", ""): local.replace(f"{b}\n\n", ""),
        # Both, with what's between them
        "One.\n\nThree.\n": "One.\n\nThree.\n",
        # One moved
        f"One.\n\nTwo.\n\n{shown_b}\n\nThree.\n\n{shown_a}\n": (
            f"One.\n\nTwo.\n\n{b}\n\nThree.\n\n{a}\n"
        ),
        # One shown again
        f"{base}\n{shown_a}\n": f"{local}\n{a}\n",
    }
    for remote, expected in cases.items():
        merged = merge(base, local, remote)
        assert not merged.n_conflicts
        assert merged.text.strip() == expected.strip()
        assert len(get_frozen_figures(merged.text, "x.md")) == len(
            {n for n in "ab" if f"/{n}.png" in remote}
        )

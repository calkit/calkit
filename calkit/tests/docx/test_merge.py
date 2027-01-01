"""Tests for deciding a reviewed document's changes item by item."""

import dataclasses
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import pytest
from typer.testing import CliRunner

import calkit.cli.latex
import calkit.cli.quarto
import calkit.docx
import calkit.docx.merge
import calkit.latex
import calkit.pptx
import calkit.presentations
import calkit.quarto
from calkit.cli.main.core import app
from calkit.models.docx import LatexDocxMerge

FIXTURES = Path(__file__).parent.parent.parent.parent / "test" / "docx"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    os.makedirs("paper")
    os.makedirs("reviews")
    for name in ["main.tex", "methods.tex"]:
        shutil.copy(FIXTURES / name, f"paper/{name}")
    shutil.copy(FIXTURES / "returned.docx", "reviews/returned.docx")
    subprocess.run(["git", "init", "-q"], check=True)
    return tmp_path


def test_plan_and_decide(project: Path) -> None:
    plan = calkit.docx.merge.plan("reviews/returned.docx")
    assert plan.source == "paper/main.tex"
    assert set(plan.paths) == {"paper/main.tex", "paper/methods.tex"}
    # Both of the reviewer's edits are still tracked, so nothing applies
    # unless the lead says so
    assert [e.status for e in plan.edits] == ["pending", "pending"]
    assert all(e.result is not None for e in plan.edits)
    assert all(e.authors == ["Bachant, Pete"] for e in plan.edits)
    main_edit = next(e for e in plan.edits if e.path == "paper/main.tex")
    methods_edit = next(e for e in plan.edits if e.path == "paper/methods.tex")
    assert "as shown by" in main_edit.proposed
    assert "sampling frequency" in methods_edit.sent
    assert main_edit.source and main_edit.result != main_edit.source
    # The reviewer's comment is new; the thread that went out is unchanged
    statuses = {c.entries[0].author: c.status for c in plan.comments}
    assert statuses["A. Reviewer"] == "new"
    assert statuses["T. Author"] == "unchanged"
    # Apply as the CLI would: pending edits wait, comments land
    record = calkit.docx.merge.apply(plan)
    assert [c.status for c in record.changes] == ["pending", "pending"]
    assert record.comments_added == 1
    assert "as shown by" not in Path("paper/main.tex").read_text()
    assert "%   A. Reviewer" in Path("paper/main.tex").read_text()
    # Now decide: take one, decline the other, and keep the comment out
    plan = calkit.docx.merge.plan("reviews/returned.docx")
    reviewer = next(
        c for c in plan.comments if c.entries[0].author == "A. Reviewer"
    )
    assert reviewer.status == "unchanged"
    record = calkit.docx.merge.apply(
        plan, accept={main_edit.key}, reject={methods_edit.key}
    )
    by_key = {c.key: c.status for c in record.changes}
    assert by_key == {main_edit.key: "applied", methods_edit.key: "rejected"}
    assert (
        "as shown by \\citet{smith2020}" in Path("paper/main.tex").read_text()
    )
    assert "sampling frequency" in Path("paper/methods.tex").read_text()
    (path,) = calkit.docx.merge.write_record(record)
    assert LatexDocxMerge.model_validate_json(
        Path(path).read_text(encoding="utf-8")
    )
    # The decisions stick on the next pass
    plan = calkit.docx.merge.plan("reviews/returned.docx")
    by_key = {e.key: e.status for e in plan.edits}
    assert by_key == {
        main_edit.key: "already-applied",
        methods_edit.key: "rejected",
    }
    record = calkit.docx.merge.apply(plan, accept=set())
    assert {c.status for c in record.changes} == {
        "already-applied",
        "rejected",
    }
    # Dismissing a comment removes nothing but is remembered too
    plan = calkit.docx.merge.plan("reviews/returned.docx")
    record = calkit.docx.merge.apply(
        plan, accept=set(), dismiss={reviewer.key}
    )
    assert next(
        c for c in record.comments if c.key == reviewer.key
    ).status == ("dismissed")
    calkit.docx.merge.write_record(record)
    plan = calkit.docx.merge.plan("reviews/returned.docx")
    assert (
        next(c for c in plan.comments if c.key == reviewer.key).status
        == "dismissed"
    )
    assert "Applied 0 edits" in calkit.docx.merge.summary(record)


def test_plan_rejects_foreign_documents(project: Path) -> None:
    shutil.copy(FIXTURES / "word-import.docx", "reviews/foreign.docx")
    with pytest.raises(calkit.docx.merge.NotAnExportError):
        calkit.docx.merge.plan("reviews/foreign.docx")


def test_plan_from_outside_the_project(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(project.parent)
    plan = calkit.docx.merge.plan("reviews/returned.docx", wdir=str(project))
    assert plan.wdir == str(project)
    assert set(plan.paths) == {"paper/main.tex", "paper/methods.tex"}
    keys = [e.key for e in plan.edits]
    record = calkit.docx.merge.apply(plan, accept=set(keys))
    assert [c.status for c in record.changes] == ["applied", "applied"]
    assert "as shown by" in (project / "paper/main.tex").read_text()
    (rel,) = calkit.docx.merge.write_record(record, wdir=str(project))
    assert not os.path.isabs(rel) and (project / rel).is_file()
    assert not os.path.exists(project.parent / rel)
    plan = calkit.docx.merge.plan("reviews/returned.docx", wdir=str(project))
    assert {e.status for e in plan.edits} == {"already-applied"}


def test_plan_figures_changed(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def get_changed(status: str = "new") -> dict[str, list[str]]:
        plan = calkit.docx.merge.plan("reviews/figures.docx")
        return {
            c.entries[0].text: c.figures_changed
            for c in plan.comments
            if c.status == status
        }

    fig = "paper/fig1.pdf"
    Path(fig).write_bytes(b"as exported")
    # Comments on the picture, its caption, prose citing it, and prose that
    # has nothing to do with it
    doc = calkit.docx.Document("reviews/returned.docx")
    ps = list(doc.doc.iter(calkit.docx._tag(calkit.docx.W, "p")))
    texts = doc.paragraph_texts
    caption_n = next(
        n for n, t in enumerate(texts) if t.startswith("Figure 1:")
    )
    picture_n = max(n for n in doc.paragraphs_with_images if n < caption_n)
    citing_n = next(n for n, t in enumerate(texts) if t.startswith("where"))
    other_n = next(n for n, t in enumerate(texts) if t.startswith("We meas"))
    ns = {
        "picture": picture_n,
        "caption": caption_n,
        "citing": citing_n,
        "other": other_n,
    }
    doc.add_comments(
        [[("B. Reviewer", name)] for name in ns], [ps[n] for n in ns.values()]
    )
    original = doc.read_original()
    assert original is not None and original.figures == {}
    doc.save("reviews/figures.docx")
    # An export from before figures were recorded can't say, though one on
    # the picture is still on its caption, not the prose before it
    assert not any(get_changed().values())
    plan = calkit.docx.merge.plan("reviews/figures.docx")
    by_text = {c.entries[0].text: c for c in plan.comments}
    assert by_text["picture"].path == "paper/main.tex"
    assert by_text["picture"].lineno == by_text["caption"].lineno
    assert by_text["picture"].highlight is None
    assert by_text["citing"].path == "paper/methods.tex"
    # Nothing has changed since the export
    wake = calkit.presentations.ProjectRef("calkit.io", "alice", "wake")
    sent = dataclasses.replace(
        original,
        figures={fig: calkit.get_md5(fig)},
        uri=f"{wake.uri}/paper/main.tex?kind=document&rev=abc1234",
        dirty=True,
        project=wake,
    )
    doc.write_original(sent)
    doc.save("reviews/figures.docx")
    reread = doc.read_original()
    assert reread == sent
    assert calkit.docx.merge.plan("reviews/figures.docx").dirty
    # Said in full, since the document leaves the project
    xml = doc.parts["customXml/item1.xml"].decode()
    assert f"{wake.uri}/{fig}?kind=figure" in xml
    assert not any(get_changed().values())
    # The pipeline redraws it
    Path(fig).write_bytes(b"redrawn")
    expected = {"picture": [fig], "caption": [fig], "citing": [fig]}
    assert {k: v for k, v in get_changed().items() if v} == expected
    # As it's known from DVC's records where the file isn't, e.g., the hub,
    # with paths in them relative to the stage's folder
    os.remove(fig)
    assert not any(get_changed().values())
    Path("dvc.yaml").write_text(
        "stages:\n  plot:\n    cmd: plot\n    wdir: paper\n"
    )
    lock = "stages:\n  plot:\n    outs:\n    - path: fig1.pdf\n      md5: {}\n"
    Path("dvc.lock").write_text(lock.format("abc"))
    assert {k: v for k, v in get_changed().items() if v} == expected
    Path("dvc.lock").write_text(lock.format(reread.figures[fig]))
    assert not any(get_changed().values())
    os.remove("dvc.lock")
    Path(fig + ".dvc").write_text("outs:\n- path: fig1.pdf\n  md5: abc\n")
    assert {k: v for k, v in get_changed().items() if v} == expected
    # The CLI says so, and it's kept in the record, since the comment goes in
    # the source without it
    calkit.cli.latex.merge_docx("reviews/figures.docx")
    captured = capsys.readouterr()
    said = " ".join((captured.out + captured.err).split())
    assert said.count(f"is about a figure changed since export: {fig}") == 3
    (path,) = Path(calkit.latex.LOCAL_DOCX_MERGES_DIR).glob("*.json")
    record = LatexDocxMerge.model_validate_json(
        path.read_text(encoding="utf-8")
    )
    flagged = {c.key for c in record.comments if c.figures_changed}
    assert flagged == {by_text[k].key for k in expected}


def test_find_shown_figures(project: Path) -> None:
    Path("paper/shown.tex").write_text(
        "\\graphicspath{{../figures/}}\n"
        "\\begin{figure}\n"
        "\\caption{Above.}\\label{fig:a}\n"
        "\\includegraphics{a}\n"
        "\\end{figure}\n"
        "\\begin{figure*}\n"
        "% \\includegraphics{old}\n"
        "\\ckfigure[width=1cm]{figures/b}\n"
        "\\includegraphics{missing}\n"
        "\\caption{Below.}\n"
        "\\label{fig:b}\n"
        "\\end{figure*}\n"
        "\\begin{table}\\caption{No picture.}\\end{table}\n"
        "\\includegraphics{../../outside.png}\n"
        "\\includegraphics[width=1cm]{a.png}\n"
    )
    tracked = {"figures/a.png", "figures/b.pdf", "figures/old.png"}
    shown = calkit.latex.find_shown_figures(
        calkit.latex.flatten("paper/shown.tex"),
        "paper/shown.tex",
        lambda p: p in tracked,
    )
    assert [(f.paths, f.labels, f.caption_below) for f in shown] == [
        (["figures/a.png"], {"fig:a"}, False),
        (["figures/b.pdf"], {"fig:b"}, True),
        ([], set(), False),
        (["figures/a.png"], set(), False),
    ]


def test_quarto_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def render(**kwargs: Any) -> None:
        # Stands in for Quarto, writing what it did beside the document
        args = kwargs["quarto_args"]
        assert kwargs["to"] == "docx" and kwargs["environment"] == "_system"
        assert Path("paper", args[args.index("--lua-filter") + 1]).is_file()
        shutil.copy(
            FIXTURES / "quarto" / "rendered.docx",
            Path("paper", args[args.index("--output") + 1]),
        )

    def replace(
        doc: calkit.docx.Document, old: str, new: str, root: Any = None
    ) -> None:
        # Type over text in Word with tracking off, where it's in one run
        (t,) = [
            t
            for t in (doc.doc if root is None else root).iter(
                calkit.docx._tag(calkit.docx.W, "t")
            )
            if old in (t.text or "")
        ]
        t.text = (t.text or "").replace(old, new)

    def find(doc: calkit.docx.Document, text: str) -> Any:
        return next(p.element for p in doc.paragraphs if text in p.text)

    def add_after(doc: calkit.docx.Document, text: str, new: str) -> None:
        para = find(doc, text)
        added = ET.Element(para.tag)
        run = ET.SubElement(added, calkit.docx._tag(calkit.docx.W, "r"))
        ET.SubElement(run, calkit.docx._tag(calkit.docx.W, "t")).text = new
        parent = doc._parents[para]
        parent.insert(list(parent).index(para) + 1, added)

    shutil.copytree(FIXTURES / "quarto", tmp_path / "paper")
    os.remove(tmp_path / "paper" / "rendered.docx")
    monkeypatch.chdir(tmp_path)
    calkit.save_calkit_info({"owner": "alice", "name": "wake"})
    subprocess.run(["git", "init", "-q"], check=True)
    monkeypatch.setattr(calkit.cli.quarto, "render_in_env", render)
    sources = ["paper.qmd", "methods.qmd", "sub/more.qmd"]
    before = {n: Path("paper", n).read_text() for n in sources}
    result = CliRunner().invoke(
        app, ["quarto", "to-docx", "paper/paper.qmd", "-e", "_system", "--log"]
    )
    assert result.exit_code == 0, result.output
    assert set(os.listdir("paper")) == {
        *os.listdir(FIXTURES / "quarto"),
        "paper-for-review.docx",
    } - {"rendered.docx"}
    assert len(os.listdir(".calkit/quarto/docx-exports")) == 1
    sent = calkit.docx.Document("paper/paper-for-review.docx")
    original = sent.read_original()
    assert original is not None
    assert (original.uri or "").startswith(
        "calkit://calkit.io/alice/wake/paper/paper.qmd?kind=document"
    )
    assert list(original.figures) == ["paper/wake.png"]
    # Merged as it was sent, nothing changes
    record = calkit.docx.merge.apply(
        calkit.docx.merge.plan("paper/paper-for-review.docx")
    )
    assert record.changes == []
    assert [c.status for c in record.comments] == ["unchanged"]
    assert {n: Path("paper", n).read_text() for n in sources} == before
    # Mark it up: what's typed, then what isn't
    doc = calkit.docx.Document("paper/paper-for-review.docx")
    for old, new in [
        ("Wake recovery behind a turbine", "Wake recovery past a turbine"),
        ("a model turbine recovers", "a small turbine recovers"),
        ("behind the turbine, as shown", "past the rotor, as shown"),
        ("The first item describes", "The first bullet describes"),
        ("Velocity deficit behind", "Speed deficit behind"),
        ("Output made by", "Results made by"),
        ("averaged over ten", "averaged over *twenty*"),
        ("Nested text comes", "This text comes"),
        ("9 m/s", "11 m/s"),
        ("explains a caveat", "explains one caveat"),
        # Filled in, or printed by code
        ("The mean was 3 meters", "The mean was 4 meters"),
        ("mean is 3.14 units", "mean is 3.15 units"),
        ("Figure\u00a01", "Figure\u00a02"),
    ]:
        if old.startswith("Figure"):
            # A reference in the text
            replace(doc, old, new, find(doc, "details of the setup"))
        else:
            replace(doc, old, new)
    for math in doc.doc.iter(calkit.docx._tag(calkit.docx.M, "oMath")):
        t = next(t for t in math.iter() if "8" in (t.text or ""))
        t.text = (t.text or "").replace("8", "7")
    notes = calkit.docx._parse(doc.parts["word/footnotes.xml"])
    replace(doc, "says more", "says less", notes)
    doc.parts["word/footnotes.xml"] = ET.tostring(notes)
    add_after(doc, "averaged over", "We also logged 5_000 samples.")
    add_after(doc, "The second item", "A third item.")
    gone = find(doc, "A footnote goes here")
    doc._parents[gone].remove(gone)
    # A callout's icon is one too
    *_, picture = [
        p
        for p in doc.doc.iter(calkit.docx._tag(calkit.docx.W, "p"))
        if next(p.iter(calkit.docx._tag(calkit.docx.W, "drawing")), None)
        is not None
    ]
    doc.add_comments(
        [
            [("Ann", "Cite the newer paper")],
            [("Ann", "Use a log scale")],
            [("Ann", "Round these")],
            [("Ann", "Which mean?")],
            [("Ann", "Shorter title?")],
        ],
        [
            find(doc, "past the rotor"),
            picture,
            find(doc, "5 m/s"),
            find(doc, "3.15 units"),
            find(doc, "Wake recovery"),
        ],
        [("earlier work", 0), None, None, None, None],
    )
    os.makedirs("reviews")
    doc.save("reviews/returned.docx")
    result = CliRunner().invoke(
        app, ["quarto", "merge-docx", "reviews/returned.docx"]
    )
    assert result.exit_code == 0, result.output
    after = {n: Path("paper", n).read_text() for n in sources}
    for n, expected in [
        ("paper.qmd", "title: Wake recovery past a turbine\n"),
        ("paper.qmd", "  We measure how the wake behind a small turbine rec"),
        ("paper.qmd", "recovers *slowly* past the rotor, as shown by "),
        ("paper.qmd", "- The first bullet describes the tunnel.\n"),
        ("paper.qmd", "  turbine model.\n- A third item.\n\n$$\n"),
        ("paper.qmd", "$\\Delta U = 7 x / D$ at\n"),
        ("paper.qmd", "C_T = \\frac{7 a}{D^2}\n$$ {#eq-ct}\n"),
        ("paper.qmd", "explains one caveat"),
        ("paper.qmd", "![Speed deficit behind the turbine.](wake.png){#fig"),
        ("paper.qmd", "#| tbl-cap: Results made by the code cell.\n"),
        ("paper.qmd", "| High | 11 m/s |\n"),
        ("paper.qmd", "[^1]: The footnote text says less.\n"),
        ("methods.qmd", "averaged over \\*twenty\\* minutes.\n\nWe also l"),
        ("methods.qmd", "We also logged 5\\_000 samples.\n\n{{< include"),
        ("sub/more.qmd", "This text comes from a file in a subfolder."),
        # Left as they were
        ("paper.qmd", "The mean was `r 1 + 2` meters per second"),
        ("paper.qmd", 'cat("The computed mean is 3.14 units here.")'),
        ("paper.qmd", "See @sec-intro and @fig-wake for **details** of"),
        ("paper.qmd", "A footnote goes here.[^1]"),
        # Comments
        ("paper.qmd", "earlier\nwork [@lee2018]"),
        ("paper.qmd", ": Cases that were run. {#tbl-cases}\n\n[>> Round"),
        ("paper.qmd", "(wake.png){#fig-wake}\n\n[>> Use a log scale]"),
        ("paper.qmd", 'here.")\n```\n\n[>> Which mean?]'),
        ("paper.qmd", "---\n\n[>> Shorter title?]"),
        ("paper.qmd", "[>> Is this the right reference?]{#c-aaaa1111 "),
    ]:
        assert expected in after[n], (expected, after[n])
    threads = calkit.quarto.parse_comments(after["paper.qmd"])
    assert len(threads) == 6
    for what in ["The mean was 4", "3.15", "See Section 1 and Figure 2"]:
        plan = calkit.docx.merge.plan("reviews/returned.docx")
        (edit,) = [e for e in plan.edits if what in e.proposed]
        assert edit.status == "unplaced", edit
    assert "isn't typed in the source" in result.output
    assert "removed in Word" in result.output
    # Merged again, it's all there already
    plan = calkit.docx.merge.plan("reviews/returned.docx")
    assert {e.status for e in plan.edits} == {"already-applied", "unplaced"}
    assert {c.status for c in plan.comments} == {"unchanged"}
    calkit.docx.merge.apply(plan)
    assert {n: Path("paper", n).read_text() for n in sources} == after
    # A second reviewer's copy of the same export, tracking changes, with
    # one where the first changed the same words
    doc = calkit.docx.Document("paper/paper-for-review.docx")
    replace(doc, "5 m/s", "4 m/s")
    replace(doc, "behind the turbine, as shown", "near the turbine, as shown")
    old, new = "The second item", "Our second item"
    para = find(doc, old)
    run = next(
        r
        for r in para.iter(calkit.docx._tag(calkit.docx.W, "r"))
        if old in "".join(r.itertext())
    )
    for tag, text in [("del", old), ("ins", new)]:
        change = ET.Element(calkit.docx._tag(calkit.docx.W, tag))
        change.set(calkit.docx._tag(calkit.docx.W, "author"), "Cy")
        new_run = ET.SubElement(change, run.tag)
        ET.SubElement(
            new_run,
            calkit.docx._tag(
                calkit.docx.W, "delText" if tag == "del" else "t"
            ),
        ).text = text
        para.insert(list(para).index(run), change)
    replace(doc, old, "", run)
    doc.save("reviews/second.docx")
    plan = calkit.docx.merge.plan("reviews/second.docx")
    statuses = {e.proposed: (e.status, e.authors) for e in plan.edits}
    assert statuses.pop("4 m/s") == ("applicable", [])
    assert statuses.pop("Our second item describes the turbine model.") == (
        "pending",
        ["Cy"],
    )
    ((status, _),) = statuses.values()
    assert status == "unplaced"
    calkit.docx.merge.apply(plan, accept={e.key for e in plan.edits})
    text = Path("paper/paper.qmd").read_text()
    assert "| Low  | 4 m/s |\n| High | 11 m/s |\n" in text
    assert "- Our second item describes the\n  turbine model.\n" in text
    assert "past the rotor, as shown by" in text
    # A figure remade since is pointed out on what's about it
    Path("paper/wake.png").write_bytes(b"new")
    plan = calkit.docx.merge.plan("reviews/returned.docx")
    flagged = {
        *(e.proposed for e in plan.edits if e.figures_changed),
        *(c.entries[0].text for c in plan.comments if c.figures_changed),
    }
    assert "Use a log scale" in flagged
    assert "Figure 1: Speed deficit behind the turbine." in flagged
    assert "Cite the newer paper" not in flagged


def test_quarto_outputs_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def render_in_env(target_path: str, **kwargs: Any) -> str:
        # Stands in for Quarto, writing what it did beside the document
        for name, out in [("rendered.docx", "paper"), ("talk.pptx", "talk")]:
            if Path(target_path).stem == out:
                shutil.copyfile(
                    FIXTURES / "quarto" / name,
                    f"paper/{out}{Path(name).suffix}",
                )
        return str(tmp_path)

    def read_parts(path: str) -> dict[str, str]:
        with zipfile.ZipFile(path) as z:
            return {
                n: z.read(n).decode("utf-8", "surrogateescape")
                for n in z.namelist()
            }

    def write_parts(path: str, parts: dict[str, str]) -> None:
        with zipfile.ZipFile(path, "w") as z:
            for n, text in parts.items():
                z.writestr(n, text.encode("utf-8", "surrogateescape"))

    def merge(path: str) -> str:
        kind = Path(path).suffix[1:]
        result = CliRunner().invoke(app, ["quarto", f"merge-{kind}", path])
        assert result.exit_code == 0, result.output
        return " ".join(result.output.split())

    shutil.copytree(FIXTURES / "quarto", tmp_path / "paper")
    for name in ["rendered.docx", "talk.pptx"]:
        os.remove(tmp_path / "paper" / name)
    monkeypatch.chdir(tmp_path)
    calkit.save_calkit_info({"owner": "alice", "name": "wake"})
    subprocess.run(["git", "init", "-q"], check=True)
    monkeypatch.setattr(calkit.cli.quarto, "render_in_env", render_in_env)
    sources = ["paper.qmd", "methods.qmd", "sub/more.qmd", "talk.qmd"]
    before = {n: Path("paper", n).read_text() for n in sources}
    # Rendering says in what it made where each paragraph is from, the same
    # way each time, and leaves the rest as Quarto made it
    for stem, ext in [("paper", "docx"), ("talk", "pptx")]:
        outputs = []
        for _ in range(2):
            result = CliRunner().invoke(
                app, ["quarto", "render", f"paper/{stem}.qmd", "-e", "_system"]
            )
            assert result.exit_code == 0, result.output
            assert "Warning" not in result.output
            outputs.append(Path(f"paper/{stem}.{ext}").read_bytes())
        assert outputs[0] == outputs[1]
        mode = os.stat(f"paper/{stem}.{ext}").st_mode
        assert mode == os.stat("calkit.yaml").st_mode
        # A copy nobody changed merges to nothing
        shutil.copyfile(f"paper/{stem}.{ext}", f"same.{ext}")
        assert "Applied 0 edits (0 already there, 0 pending, 0" in merge(
            f"same.{ext}"
        )
    assert {n: Path("paper", n).read_text() for n in sources} == before
    parts = read_parts("paper/paper.docx")
    rendered = read_parts(str(FIXTURES / "quarto" / "rendered.docx"))
    assert parts["word/settings.xml"] == rendered["word/settings.xml"]
    assert parts["word/comments.xml"] == rendered["word/comments.xml"]
    parts = read_parts("paper/talk.pptx")
    rendered = read_parts(str(FIXTURES / "quarto" / "talk.pptx"))
    slides = [n for n in parts if n.startswith("ppt/slides/")]
    assert all(parts[n] == rendered[n] for n in slides)
    # The Word document merges as an export does, without tracked changes
    doc = calkit.docx.Document("paper/paper.docx")
    (t,) = [
        t
        for t in doc.doc.iter(calkit.docx._tag(calkit.docx.W, "t"))
        if "a model turbine recovers" in (t.text or "")
    ]
    t.text = (t.text or "").replace("a model", "a small")
    doc.save("returned.docx")
    assert "Applied 1 edits" in merge("returned.docx")
    assert "a small turbine rec" in Path("paper/paper.qmd").read_text()
    # A deck changed on its slides and in its notes, with a comment on
    # selected text, one on a picture, and one from an older PowerPoint
    sent = read_parts("paper/talk.pptx")
    parts = dict(sent)
    for slide, old, new in [
        (2, "a wind farm power", "a wind farm a tenth of its power"),
        (2, "<m:t>2</m:t>", "<m:t>3</m:t>"),
        (3, "Mean velocity", "Time-averaged velocity"),
        (4, "0.6", "0.7"),
        (5, "<m:t>p</m:t>", "<m:t>q</m:t>"),
        (6, "Right side text", "Right-hand text"),
    ]:
        name = f"ppt/slides/slide{slide}.xml"
        assert parts[name].count(old) == 1, (old, parts[name])
        parts[name] = parts[name].replace(old, new)
    head, tail = parts["ppt/slides/slide2.xml"].split("of its power", 1)
    parts["ppt/slides/slide2.xml"] = head + tail.replace(
        "</a:p>",
        "</a:p><a:p><a:r><a:t>They load blades too</a:t></a:r></a:p>",
        1,
    ).join(["of its power", ""])
    notes = "ppt/notesSlides/notesSlide1.xml"
    parts[notes] = parts[notes].replace("the crew", "the whole crew")
    a_ns = calkit.pptx.A
    p188 = calkit.pptx.P188
    parts["ppt/authors.xml"] = (
        f'<x:authorLst xmlns:x="{p188}"><x:author id="{{A}}" name="Ann"/>'
        "</x:authorLst>"
    )
    parts["ppt/commentAuthors.xml"] = (
        f'<p:cmAuthorLst xmlns:p="{calkit.pptx.P}">'
        '<p:cmAuthor id="0" name="Cy"/></p:cmAuthorLst>'
    )
    (pic_id,) = re.findall(
        r'<p:pic>.*?<p:cNvPr[^>]* id="(\d+)"', parts["ppt/slides/slide3.xml"]
    )

    def body(text: str) -> str:
        return (
            f'<x:txBody xmlns:a="{a_ns}"><a:p><a:r><a:t>{text}</a:t></a:r>'
            "</a:p></x:txBody>"
        )

    for slide, kind, comments in [
        (
            6,
            "http://schemas.microsoft.com/office/2018/10/relationships",
            f'<x:cmLst xmlns:x="{p188}" xmlns:c="urn:c"><x:cm id="{{C1}}" '
            'authorId="{A}" created="2027-01-01T10:00:00.000"><c:txMkLst>'
            '<c:spMk id="3"/><c:txMk cp="10" len="4"/></c:txMkLst>'
            '<x:replyLst><x:reply id="{R1}" authorId="{A}">'
            f"{body('Never mind')}</x:reply></x:replyLst>"
            f"{body('Which text?')}</x:cm></x:cmLst>",
        ),
        (
            3,
            "http://schemas.microsoft.com/office/2018/10/relationships",
            f'<x:cmLst xmlns:x="{p188}" xmlns:c="urn:c"><x:cm id="{{C2}}" '
            f'authorId="{{A}}" status="resolved"><c:picMk id="{pic_id}"/>'
            f"{body('Bigger labels?')}</x:cm></x:cmLst>",
        ),
        (
            4,
            calkit.pptx.R,
            f'<p:cmLst xmlns:p="{calkit.pptx.P}"><p:cm authorId="0" '
            'dt="2020-01-01T10:00:00.000" idx="1"><p:pos x="1" y="1"/>'
            "<p:text>Any more cases?</p:text></p:cm></p:cmLst>",
        ),
    ]:
        parts[f"ppt/comments/comment{slide}.xml"] = comments
        rels = f"ppt/slides/_rels/slide{slide}.xml.rels"
        parts[rels] = parts[rels].replace(
            "</Relationships>",
            f'<Relationship Id="rIdC" Type="{kind}/comments" '
            f'Target="../comments/comment{slide}.xml"/></Relationships>',
        )
    # What PowerPoint keeps beside math, for apps that can't show it, isn't
    # more text
    name = "ppt/slides/slide5.xml"
    parts[name] = parts[name].replace(
        "</mc:Choice>",
        "</mc:Choice><mc:Fallback><p:sp><p:txBody><a:p><a:r><a:t>Old"
        "</a:t></a:r></a:p></p:txBody></p:sp></mc:Fallback>",
    )
    write_parts("returned.pptx", parts)
    assert "Applied 8 edits" in merge("returned.pptx")
    after = Path("paper/talk.qmd").read_text()
    for expected in [
        "---\nfilters:\n  - at: pre-ast\n    path: calkit\ntitle:",
        "- Wakes cost a wind farm a tenth of its power\n- They load blades",
        "$E = m c^3$ here",
        "Remember to thank the whole crew.",
        "![Time-averaged velocity in the wake](wake.png){#fig-wake}\n\n"
        "[>> Bigger labels?]",
        "| Gust | 0.7     |",
        "= -\\nabla q",
        "Left side [!! text][>> Which text?]",
        "[>> Never mind]{reply-to=",
        "## Rates[>> Any more cases?]",
        "Right-hand text.",
    ]:
        assert expected in after, (expected, after)
    threads = calkit.quarto.parse_comments(after)
    assert [(t.entries[0].author, t.resolved) for t in threads] == [
        ("Ann", True),
        ("Cy", False),
        ("Ann", False),
    ]
    # Merged again, it's all there already
    output = merge("returned.pptx")
    assert "Applied 0 edits (8 already there, 0 pending, 0" in output
    assert Path("paper/talk.qmd").read_text() == after
    # Another reviewer's, from an app that numbers slides and shapes again,
    # with a slide added, one removed, and one moved
    Path("paper/talk.qmd").write_text(before["talk.qmd"])
    parts = dict(sent)
    for name in slides:
        if name.endswith(".xml"):
            parts[name] = re.sub(
                r'(<p:cNvPr[^>]* )id="(\d+)"',
                lambda m: f'{m.group(1)}id="{int(m.group(2)) + 40}"',
                parts[name],
            )
    parts["ppt/slides/slide1.xml"] = re.sub(
        r"<a:t>[^<]*</a:t>",
        "<a:t>Brand new</a:t>",
        parts["ppt/slides/slide1.xml"],
    )
    parts["ppt/slides/slide6.xml"] = parts["ppt/slides/slide6.xml"].replace(
        "Two columns", "Both columns"
    )
    main = "ppt/presentation.xml"
    ids = re.findall(r"<p:sldId [^>]*/>", parts[main])
    assert len(ids) == 6
    order = [ids[1], ids[0], ids[5], ids[3], ids[4]]
    parts[main] = re.sub(
        r"<p:sldId .*<p:sldId [^>]*/>",
        "".join(
            re.sub(r' id="\d+"', f' id="{900 + i}"', s)
            for i, s in enumerate(order)
        ),
        parts[main],
        flags=re.S,
    )
    write_parts("second.pptx", parts)
    plan = calkit.docx.merge.plan("second.pptx")
    assert "Slides were reordered" in " ".join(plan.warnings)
    statuses = {(e.sent, e.proposed): e.status for e in plan.edits}
    assert statuses.pop(("Two columns", "Both columns")) == "applicable"
    for gone in ["Measured wake", "Wakes behind turbines"]:
        assert (gone, "") in statuses
    assert ("", "Brand new") in statuses
    assert set(statuses.values()) == {"unplaced"}
    # Declining one reviewer's change doesn't decline another's to the same
    # paragraph
    for name, new in [("a.pptx", "Blade wakes"), ("b.pptx", "Wake basics")]:
        parts = dict(sent)
        parts["ppt/slides/slide2.xml"] = parts[
            "ppt/slides/slide2.xml"
        ].replace("Background", new)
        write_parts(name, parts)
    plan = calkit.docx.merge.plan("a.pptx")
    (edit,) = plan.edits
    record = calkit.docx.merge.apply(plan, accept=set(), reject={edit.key})
    calkit.docx.merge.write_record(record, source=plan.source)
    assert [
        calkit.docx.merge.plan(n).edits[0].status for n in ("a.pptx", "b.pptx")
    ] == ["rejected", "applicable"]
    # A deck Quarto made without Calkit can't say where it's from
    shutil.copyfile(FIXTURES / "quarto" / "talk.pptx", "plain.pptx")
    with pytest.raises(calkit.docx.merge.NotAnExportError):
        calkit.docx.merge.plan("plain.pptx")

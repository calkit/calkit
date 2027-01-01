"""Tests for deciding a reviewed document's changes item by item."""

import dataclasses
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import calkit.cli.latex
import calkit.docx
import calkit.docx.merge
import calkit.latex
import calkit.presentations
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
    assert LatexDocxMerge.model_validate_json(Path(path).read_text())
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
    record = LatexDocxMerge.model_validate_json(path.read_text())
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

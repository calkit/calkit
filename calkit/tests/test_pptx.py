import hashlib
import io
import os
import posixpath
import shutil
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import git
import pypdfium2 as pdfium
import pytest
from PIL import Image

from calkit.pptx import (
    CT,
    A,
    P,
    Placement,
    Presentation,
    R,
    update_components,
    update_figures,
)

FIXTURE = os.path.join(
    os.path.dirname(__file__), "..", "..", "test", "figures.pptx"
)


def test_update_figures(tmp_path: Path) -> None:
    def pictures(path: Path, slide: int) -> dict[str, dict]:
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read(f"ppt/slides/slide{slide}.xml"))
            rels = {
                r.get("Id"): posixpath.normpath(
                    posixpath.join("ppt/slides", r.get("Target", ""))
                )
                for r in ET.fromstring(
                    z.read(f"ppt/slides/_rels/slide{slide}.xml.rels")
                )
            }
            out = {}
            for pic in root.iter(f"{{{P}}}pic"):
                name = pic.find(f"{{{P}}}nvPicPr/{{{P}}}cNvPr")
                blip_fill = pic.find(f"{{{P}}}blipFill")
                assert name is not None and blip_fill is not None
                blip = blip_fill.find(f"{{{A}}}blip")
                size = pic.find(f"{{{P}}}spPr/{{{A}}}xfrm/{{{A}}}ext")
                assert blip is not None and size is not None
                media = rels[blip.get(f"{{{R}}}embed")]
                out[name.get("name", "")] = {
                    "media": media,
                    "data": z.read(media),
                    "cx": int(size.get("cx", 0)),
                    "cy": int(size.get("cy", 0)),
                    "cropped": blip_fill.find(f"{{{A}}}srcRect") is not None,
                }
            return out

    def media(path: Path) -> list[str]:
        with zipfile.ZipFile(path) as z:
            return sorted(n for n in z.namelist() if "/media/" in n)

    deck = tmp_path / "deck.pptx"
    shutil.copy(FIXTURE, deck)
    original = deck.read_bytes()
    # A wide plot, a tall PDF, and a JPEG logo
    Image.new("RGB", (600, 200), "orange").save(tmp_path / "wide.png")
    Image.new("RGB", (200, 400), "purple").save(tmp_path / "tall.pdf")
    Image.new("RGB", (50, 50), "black").save(tmp_path / "logo.jpg")
    wide = (tmp_path / "wide.png").read_bytes()
    before = {n: pictures(deck, n) for n in (1, 2, 3)}
    # What can't be placed says why, and writes nothing
    for placements, error in [
        ([Placement(slide=9, path="wide.png")], "has 3 slides"),
        ([Placement(slide=2, path="wide.png")], "has 2 pictures"),
        (
            [Placement(slide=2, path="wide.png", picture="Nope")],
            "no picture named 'Nope'",
        ),
        ([Placement(slide=1, path="gone.png")], "doesn't exist"),
        (
            [
                Placement(slide=1, path=str(tmp_path / "wide.png")),
                Placement(slide=9, path=str(tmp_path / "wide.png")),
            ],
            "has 3 slides",
        ),
    ]:
        with pytest.raises(ValueError, match=error):
            update_figures(str(deck), placements)
    (tmp_path / "plot.svg").write_text("<svg/>")
    with pytest.raises(ValueError, match="PNG, JPEG, GIF, or PDF"):
        update_figures(
            str(deck), [Placement(slide=1, path=str(tmp_path / "plot.svg"))]
        )
    with pytest.raises(ValueError, match="isn't a PowerPoint file"):
        update_figures(str(tmp_path / "wide.png"), [])
    assert deck.read_bytes() == original
    # The only picture on slide 1, into a new file: as wide as it was, its
    # height from the plot's shape, and its crop gone, while slide 2 still
    # shows the image the two shared
    out = tmp_path / "out" / "deck.pptx"
    update_figures(
        str(deck),
        [Placement(slide=1, path=str(tmp_path / "wide.png"))],
        output=str(out),
    )
    assert deck.read_bytes() == original
    plot = pictures(out, 1)["Plot"]
    assert plot["data"] == wide
    assert plot["cx"] == before[1]["Plot"]["cx"]
    assert plot["cy"] == round(plot["cx"] / 3)
    assert before[1]["Plot"]["cropped"] and not plot["cropped"]
    assert pictures(out, 2) == before[2]
    assert len(media(out)) == 4
    # Slide 2's, in place: the same plot is stored once, the image nothing
    # shows anymore is gone, and the logo, as a JPEG, gets its type listed
    update_figures(
        str(out),
        [
            Placement(
                slide=2, path=str(tmp_path / "wide.png"), picture="Plot"
            ),
            Placement(
                slide=2, path=str(tmp_path / "logo.jpg"), picture="Logo"
            ),
        ],
    )
    after = pictures(out, 2)
    assert after["Plot"]["media"] == plot["media"]
    assert after["Plot"]["cy"] == round(after["Plot"]["cx"] / 3)
    assert after["Logo"]["cy"] == after["Logo"]["cx"]
    assert before[1]["Plot"]["media"] not in media(out)
    assert before[2]["Logo"]["media"] not in media(out)
    with zipfile.ZipFile(out) as z:
        types = ET.fromstring(z.read("[Content_Types].xml"))
    assert "jpg" in {
        d.get("Extension") for d in types.iter(f"{{{CT}}}Default")
    }
    # In a group stretched to twice its width, a PDF figure keeps its own
    # shape as shown
    update_figures(
        str(out),
        [Placement(slide=3, path=str(tmp_path / "tall.pdf"))],
        dpi=150,
    )
    grouped = pictures(out, 3)["Grouped"]
    assert grouped["cx"] == before[3]["Grouped"]["cx"]
    assert grouped["cy"] == round(grouped["cx"] * 2 * 2)
    with Image.open(io.BytesIO(grouped["data"])) as image:
        assert image.size == (
            pytest.approx(417, abs=1),
            pytest.approx(833, abs=1),
        )
    # The same updates make the same file
    again = tmp_path / "again.pptx"
    update_figures(
        str(deck),
        [Placement(slide=1, path=str(tmp_path / "wide.png"))],
        output=str(again),
    )
    update_figures(
        str(again),
        [
            Placement(
                slide=2, path=str(tmp_path / "wide.png"), picture="Plot"
            ),
            Placement(
                slide=2, path=str(tmp_path / "logo.jpg"), picture="Logo"
            ),
        ],
    )
    update_figures(
        str(again),
        [Placement(slide=3, path=str(tmp_path / "tall.pdf"))],
        dpi=150,
    )
    assert again.read_bytes() == out.read_bytes()
    # LibreOffice opens it, when it's here to
    soffice = shutil.which("soffice") or next(
        (
            p
            for p in [
                "/Applications/LibreOffice.app/Contents/MacOS/soffice",
                r"C:\Program Files\LibreOffice\program\soffice.exe",
            ]
            if os.path.isfile(p)
        ),
        None,
    )
    if soffice is not None:
        subprocess.run(
            [
                soffice,
                f"-env:UserInstallation={(tmp_path / 'profile').as_uri()}",
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(tmp_path / "pdf"),
                str(out),
            ],
            capture_output=True,
            check=True,
        )
        pdf = pdfium.PdfDocument(tmp_path / "pdf" / "deck.pdf")
        try:
            assert len(pdf) == 3
        finally:
            pdf.close()


def test_presentation(tmp_path: Path) -> None:
    from calkit.pptx import Presentation

    with pytest.raises(ValueError, match="isn't a PowerPoint file"):
        Presentation(str(tmp_path / "deck.key"))
    pres = Presentation(FIXTURE)
    assert pres.slides == [f"ppt/slides/slide{n}.xml" for n in (1, 2, 3)]
    with pytest.raises(
        ValueError, match="has 3 slides, so there's no slide 4"
    ):
        pres.slide(4)
    # A hidden slide, and a slide number beside slide 2's pictures
    pres.xml(pres.slide(1)).set("show", "0")
    tree = pres.xml(pres.slide(2)).find(f"{{{P}}}cSld/{{{P}}}spTree")
    assert tree is not None
    number = ET.SubElement(tree, f"{{{P}}}sp")
    nv = ET.SubElement(number, f"{{{P}}}nvSpPr")
    ET.SubElement(
        ET.SubElement(nv, f"{{{P}}}nvPr"), f"{{{P}}}ph", type="sldNum"
    )
    pres.save(str(tmp_path / "hidden.pptx"))
    # Unhidden, and cleared down to what the template puts on every slide
    pres = Presentation(str(tmp_path / "hidden.pptx"))
    assert pres.xml(pres.slide(1)).get("show") == "0"
    pres.show_hidden_slides()
    pres.clear_slide(2)
    pres.clear_slide(3)
    pres.save(str(tmp_path / "cleared.pptx"))
    pres = Presentation(str(tmp_path / "cleared.pptx"))
    assert pres.xml(pres.slide(1)).get("show") is None
    for n, kept in [
        (2, ["nvGrpSpPr", "grpSpPr", "sp"]),
        (3, ["nvGrpSpPr", "grpSpPr"]),
    ]:
        tree = pres.xml(pres.slide(n)).find(f"{{{P}}}cSld/{{{P}}}spTree")
        assert tree is not None
        assert [el.tag.split("}")[1] for el in tree] == kept
    # while the slides not cleared keep what's on them
    assert len(list(pres.xml(pres.slide(1)).iter(f"{{{P}}}pic"))) == 1


def test_update_components(tmp_path: Path) -> None:
    def read(path: Path) -> list[ET.Element]:
        with zipfile.ZipFile(path) as z:
            return [
                ET.fromstring(z.read(f"ppt/slides/slide{n}.xml"))
                for n in (1, 2)
            ]

    def table_text(slide: ET.Element) -> list[list[str]]:
        return [
            [
                "".join(t.text or "" for t in tc.iter(f"{{{A}}}t"))
                for tc in tr.findall(f"{{{A}}}tc")
            ]
            for tr in slide.iter(f"{{{A}}}tr")
        ]

    deck = tmp_path / "deck.pptx"
    shutil.copy(
        os.path.join(os.path.dirname(FIXTURE), "components.pptx"), deck
    )
    # Shapes are found by the Calkit tags in their alt text
    linked = Presentation(str(deck)).get_linked_shapes()
    assert [
        (s.slide, s.component.kind, s.component.path, s.inline) for s in linked
    ] == [
        (1, "figure", "figures/plot.png", False),
        (1, "value", "results/stats.json", False),
        (1, "value", "results/stats.json", True),
        (2, "table", "results/cases.csv", False),
    ]
    assert linked[1].component.format == "+.2f"
    # What they show can't be made yet
    with pytest.raises(ValueError, match="figures/plot.png doesn't exist"):
        update_components(str(deck), project_dir=str(tmp_path))
    (tmp_path / "figures").mkdir()
    (tmp_path / "results").mkdir()
    Image.new("RGB", (600, 200), "orange").save(tmp_path / "figures/plot.png")
    (tmp_path / "results/stats.json").write_text('{"gain": 1.3333}')
    (tmp_path / "results/cases.csv").write_text(
        "Case,Gain,Note\nA,1.33,\nB,0.5,low\n"
    )
    original = deck.read_bytes()
    done = update_components(str(deck), project_dir=str(tmp_path))
    assert [changed for _, changed in done] == [True, True, True, True]
    slide1, slide2 = read(deck)
    # The figure keeps its width and takes its own shape
    size = next(slide1.iter(f"{{{P}}}pic")).find(
        f"{{{P}}}spPr/{{{A}}}xfrm/{{{A}}}ext"
    )
    assert size is not None
    assert int(size.get("cx", 0)) == 3 * int(size.get("cy", 0))
    # The value keeps its style
    value = [
        r
        for r in slide1.iter(f"{{{A}}}r")
        if r.findtext(f"{{{A}}}t") == "+1.33"
    ]
    assert len(value) == 1
    props = value[0].find(f"{{{A}}}rPr")
    assert props is not None
    assert (props.get("b"), props.get("sz")) == ("1", "4000")
    assert props.find(f".//{{{A}}}srgbClr") is not None
    assert "Not linked" in ET.tostring(slide1, encoding="unicode")
    # A value typed in a sentence becomes a field, and the rest keeps its
    # style
    para = next(
        p
        for p in slide1.iter(f"{{{A}}}p")
        if p.find(f"{{{A}}}fld") is not None
    )
    assert "".join(t.text or "" for t in para.iter(f"{{{A}}}t")) == (
        "Gain: +1.33% of energy"
    )
    field = para.find(f"{{{A}}}fld")
    assert field is not None
    assert field.get("type") == (
        "calkit:results/stats.json?kind=value&key=gain&format=%2B.2f"
    )
    assert [
        (el.findtext(f"{{{A}}}t"), el.find(f"{{{A}}}rPr/[@i='1']") is not None)
        for el in para
        if el.tag in (f"{{{A}}}r", f"{{{A}}}fld")
    ] == [("Gain: ", False), ("+1.33", False), ("% of energy", True)]
    # The table grows to fit, keeping its width
    assert table_text(slide2) == [
        ["Case", "Gain", "Note"],
        ["A", "1.33", ""],
        ["B", "0.5", "low"],
    ]
    widths = [int(c.get("w", 0)) for c in slide2.iter(f"{{{A}}}gridCol")]
    assert len(widths) == 3 and sum(widths) == pytest.approx(914400 * 6, abs=3)
    # Nothing to change leaves the file alone
    filled = deck.read_bytes()
    assert filled != original
    done = update_components(str(deck), project_dir=str(tmp_path))
    assert [changed for _, changed in done] == [False, False, False, False]
    assert deck.read_bytes() == filled
    # A picture resized since is refitted, a line break that isn't in the
    # value is removed, and a value's style is its first run's, even when
    # that one inherits it
    edited = tmp_path / "edited.pptx"
    pres = Presentation(str(deck))
    pic, box = [s.element for s in pres.get_linked_shapes()[:2]]
    size = pic.find(f"{{{P}}}spPr/{{{A}}}xfrm/{{{A}}}ext")
    assert size is not None
    size.set("cx", str(int(size.get("cx", 0)) * 2))
    para = box.find(f"{{{P}}}txBody/{{{A}}}p")
    assert para is not None
    run = para.find(f"{{{A}}}r")
    assert run is not None
    plain = ET.Element(f"{{{A}}}r")
    ET.SubElement(plain, f"{{{A}}}t").text = "+1."
    para.insert(list(para).index(run), plain)
    para.insert(list(para).index(run), ET.Element(f"{{{A}}}br"))
    t = run.find(f"{{{A}}}t")
    assert t is not None
    t.text = "33"
    pres.save(str(edited))
    done = update_components(str(edited), project_dir=str(tmp_path))
    assert [changed for _, changed in done] == [True, True, False, False]
    slide1 = read(edited)[0]
    pic = next(slide1.iter(f"{{{P}}}pic"))
    size = pic.find(f"{{{P}}}spPr/{{{A}}}xfrm/{{{A}}}ext")
    assert size is not None
    assert int(size.get("cx", 0)) == 3 * int(size.get("cy", 0))
    value = [
        r
        for r in slide1.iter(f"{{{A}}}r")
        if r.findtext(f"{{{A}}}t") == "+1.33"
    ]
    assert len(value) == 1 and value[0].find(f"{{{A}}}rPr") is None
    assert not any(
        p.find(f"{{{A}}}br") is not None for p in slide1.iter(f"{{{A}}}p")
    )
    # Only the alt text title links a shape, so the description stays for
    # people
    pres = Presentation(str(deck))
    shapes = pres.get_linked_shapes()
    props = shapes[1].element.find(f"./*/{{{P}}}cNvPr")
    assert props is not None
    props.set("descr", "calkit:results/old.json?kind=value&key=gone")
    pres.save(str(edited))
    linked = Presentation(str(edited)).get_linked_shapes()[1]
    assert linked.component.path == "results/stats.json"
    # A table shows a result, each key beside its value, with its name
    # looked up in calkit.yaml
    shapes = pres.get_linked_shapes()
    table_props = shapes[3].element.find(f"./*/{{{P}}}cNvPr")
    assert table_props is not None
    table_props.set("title", "calkit:?kind=result&name=stats")
    pres.save(str(edited))
    (tmp_path / "calkit.yaml").write_text(
        "results:\n  - path: results/stats.json\n    name: stats\n"
    )
    done = update_components(str(edited), project_dir=str(tmp_path))
    assert done[3][0].component.path == "results/stats.json"
    assert table_text(read(edited)[1]) == [["gain", "1.3333"]]
    pres = Presentation(str(edited))
    names = {"result": {"stats": ("results/stats.json", None)}}
    table = pres.get_linked_shapes(names)[3].element
    table_props = table.find(f"./*/{{{P}}}cNvPr")
    assert table_props is not None
    table_props.set("title", "calkit:results/stats.json?kind=result&key=gain")
    pres.save(str(edited))
    with pytest.raises(ValueError, match="is a single value"):
        update_components(str(edited), project_dir=str(tmp_path))
    # A result that's one value, here picked by a key, shows in text, both a
    # text box's and in a sentence
    pres = Presentation(str(edited))
    shapes = pres.get_linked_shapes(names)
    table_props = shapes[3].element.find(f"./*/{{{P}}}cNvPr")
    assert table_props is not None
    table_props.set("title", "calkit:?kind=result&name=stats")
    box = next(s for s in shapes if s.component.key and not s.inline)
    props = box.element.find(f"./*/{{{P}}}cNvPr")
    assert props is not None
    one = "calkit:?kind=result&name=stats&key=gain&format=.1f"
    props.set("title", one)
    next(s for s in shapes if s.inline).element.set("type", one)
    pres.save(str(edited))
    done = update_components(str(edited), project_dir=str(tmp_path))
    results = [s for s, _ in done if s.component.kind == "result"]
    assert [s.component.tag for s in results] == [
        one,
        one,
        "calkit:?kind=result&name=stats",
    ]
    assert ["".join(s.element.itertext()).strip() for s in results[:2]] == [
        "1.3",
        "1.3",
    ]
    # Kept through the cache the pipeline reads
    from calkit.pptx import get_linked_components

    for _ in range(2):
        assert one in [
            c.tag for c in get_linked_components("edited.pptx", str(tmp_path))
        ]
    (tmp_path / "calkit.yaml").unlink()
    # A smaller table drops rows and columns, and an output leaves the source
    (tmp_path / "results/cases.csv").write_text("Case\nA\n")
    out = tmp_path / "out.pptx"
    update_components(str(deck), output=str(out), project_dir=str(tmp_path))
    assert table_text(read(out)[1]) == [["Case"], ["A"]]
    assert deck.read_bytes() == filled
    # Missing keys, paths outside the project, and shapes that can't show
    # what they're linked to are errors
    (tmp_path / "results/stats.json").write_text('{"other": 1}')
    with pytest.raises(ValueError, match="has no gain, which slide 1's"):
        update_components(str(deck), project_dir=str(tmp_path))
    for tag, error in [
        (
            "calkit:../secret.json?kind=value&key=k",
            "doesn't name a file in the project",
        ),
        ("calkit:figures/plot.png?kind=figure", "should be a picture"),
        ("calkit:results/stats.json?kind=values", "should be a table"),
        ("calkit:results/stats.json?key=gain", "has no kind"),
    ]:
        pres = Presentation(str(deck))
        box = [s for s in pres.get_linked_shapes() if s.component.key][0]
        props = box.element.find(f"./*/{{{P}}}cNvPr")
        assert props is not None
        props.set("title", tag)
        pres.save(str(out))
        with pytest.raises(ValueError, match=error):
            Presentation(str(out)).get_linked_shapes()
    pres = Presentation(str(deck))
    field = [s for s in pres.get_linked_shapes() if s.inline][0].element
    field.set("type", "calkit:results/cases.csv?kind=table")
    pres.save(str(out))
    with pytest.raises(ValueError, match="a field can only show one value"):
        Presentation(str(out)).get_linked_shapes()


def test_get_linked_components(tmp_path: Path) -> None:
    import shutil

    from calkit.pptx import get_linked_components

    shutil.copy(
        os.path.join(os.path.dirname(FIXTURE), "components.pptx"),
        tmp_path / "deck.pptx",
    )
    found = get_linked_components("deck.pptx", str(tmp_path))
    assert [(c.kind, c.path) for c in found] == [
        ("figure", "figures/plot.png"),
        ("value", "results/stats.json"),
        ("table", "results/cases.csv"),
    ]
    # The cache is kept out of Git
    local = tmp_path / ".calkit" / "local"
    assert (local / ".gitignore").read_text() == "*\n"
    assert (local / "pptx-links.json").is_file()
    assert get_linked_components("deck.pptx", str(tmp_path)) == found
    assert get_linked_components("missing.pptx", str(tmp_path)) == []


def add_inline_values(deck: Path, text: str, entries: list) -> None:
    from calkit.presentations import InlineValue, write_inline_values

    with zipfile.ZipFile(deck) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    slide = parts["ppt/slides/slide1.xml"].decode()
    shape = (
        '<p:cNvPr id="4" name="TextBox 3" descr="A note about the figure"/>'
    )
    slide = slide.replace(
        shape + '<p:cNvSpPr txBox="1"/><p:nvPr/>',
        shape + '<p:cNvSpPr txBox="1"/><p:nvPr><p:custDataLst>'
        '<p:tags r:id="rId99"/></p:custDataLst></p:nvPr>',
    ).replace("Not linked", text)
    parts["ppt/slides/slide1.xml"] = slide.encode()
    rels = parts["ppt/slides/_rels/slide1.xml.rels"].decode()
    parts["ppt/slides/_rels/slide1.xml.rels"] = rels.replace(
        "</Relationships>",
        '<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships/tags" Target="../tags/tag1.xml"/>'
        "</Relationships>",
    ).encode()
    from xml.sax.saxutils import quoteattr

    values = write_inline_values([InlineValue(*e) for e in entries])
    parts["ppt/tags/tag1.xml"] = (
        f'<p:tagLst xmlns:p="{P}"><p:tag name="CALKIT_VALUES" '
        f"val={quoteattr(values)}/></p:tagLst>"
    ).encode()
    types = parts["[Content_Types].xml"].decode()
    parts["[Content_Types].xml"] = types.replace(
        "</Types>",
        '<Override PartName="/ppt/tags/tag1.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.presentationml.tags+xml"/></Types>',
    ).encode()
    with zipfile.ZipFile(deck, "w") as z:
        for name, data in parts.items():
            z.writestr(name, data)


def test_inline_values_and_link(tmp_path: Path) -> None:
    from calkit.pptx import get_linked_components
    from calkit.presentations import get_figure_tag, get_value_tag

    deck = tmp_path / "deck.pptx"
    shutil.copy(
        os.path.join(os.path.dirname(FIXTURE), "components.pptx"), deck
    )
    (tmp_path / "figures").mkdir()
    (tmp_path / "results").mkdir()
    Image.new("RGB", (600, 200), "orange").save(tmp_path / "figures/plot.png")
    (tmp_path / "results/stats.json").write_text('{"gain": 1.5}')
    (tmp_path / "results/cases.csv").write_text("a,b\n1,2\n")
    tag = get_value_tag("results/stats.json", "gain", ".2f")
    # Values the add-in recorded in a shape's tags, the second occurrence
    # of its text and one edited away
    add_inline_values(
        deck,
        "Gain is 1.33, then 1.33",
        [
            (tag, "1.33", 19),
            (get_value_tag("results/stats.json", "n"), "9.99", 0),
        ],
    )
    pres = Presentation(str(deck))
    linked = pres.get_linked_shapes()
    assert [
        (s.component.tag, s.inline) for s in linked if s.name == "TextBox 3"
    ] == [(tag, True)]
    assert pres.converted
    assert [(w, v.text) for w, v in pres.unmatched] == [
        ("slide 1's 'TextBox 3'", "9.99")
    ]
    # They become fields, filled, and the one edited away stays recorded
    unmatched: list = []
    update_components(
        str(deck), project_dir=str(tmp_path), unmatched=unmatched
    )
    assert len(unmatched) == 1
    with zipfile.ZipFile(deck) as z:
        slide = ET.fromstring(z.read("ppt/slides/slide1.xml"))
        tags = z.read("ppt/tags/tag1.xml").decode()
    para = next(
        p
        for p in slide.iter(f"{{{A}}}p")
        if "Gain is" in "".join(t.text or "" for t in p.iter(f"{{{A}}}t"))
    )
    assert [
        (el.tag.split("}")[1], el.findtext(f"{{{A}}}t")) for el in para
    ] == [
        ("r", "Gain is 1.33, then "),
        ("fld", "1.50"),
    ]
    assert "9.99" in tags and "1.33" not in tags
    # The field is recorded alongside, so the add-in can see it
    from calkit.presentations import InlineValue, read_inline_values

    values = read_inline_values(
        ET.fromstring(tags).find(f"{{{P}}}tag").get("val")
    )
    assert InlineValue(tag, "1.50", 19) in values and len(values) == 2
    assert "results/stats.json" in [
        c.path for c in get_linked_components("deck.pptx", str(tmp_path))
    ]
    # Linking a value in a sentence makes a field, and a shape its tag
    pres = Presentation(str(deck))
    note = pres.get_shape(1, "TextBox 3")
    pres.link(1, note, tag, start=8, text="1.33")
    with pytest.raises(ValueError, match="doesn't show '1.33'"):
        pres.link(1, note, tag, start=8, text="1.33")
    pic = pres.get_shape(1, "Picture 1")
    other = get_figure_tag("figures/other.png")
    pres.link(1, pic, other)
    assert pres.get_component_tag(1, pic) == other
    assert "title" not in pic.find(f"{{{P}}}nvPicPr/{{{P}}}cNvPr").attrib
    with pytest.raises(ValueError, match="no shape 'Nope'"):
        pres.get_shape(1, "Nope")


def test_record_components(tmp_path: Path) -> None:
    from calkit.presentations import (
        COMPONENT_TAG,
        INLINE_VALUES_TAG,
        read_inline_values,
    )

    deck = tmp_path / "deck.pptx"
    shutil.copy(
        os.path.join(os.path.dirname(FIXTURE), "components.pptx"), deck
    )
    (tmp_path / "figures").mkdir()
    (tmp_path / "results").mkdir()
    Image.new("RGB", (600, 200), "orange").save(tmp_path / "figures/plot.png")
    (tmp_path / "results/stats.json").write_text('{"gain": 1.5}')
    (tmp_path / "results/cases.csv").write_text("a,b\n1,2\n")

    def get_values() -> list:
        pres = Presentation(str(deck))
        found = []
        for number in range(1, len(pres.slides) + 1):
            for shape in pres.get_shapes(number):
                el = pres._get_shape_tag(number, shape, INLINE_VALUES_TAG)
                if el is not None:
                    found += read_inline_values(el.get("val"))
        return [(v.text, v.start) for v in found]

    # A value typed in braces becomes a field, recorded in a new tags part,
    # and links in alt text titles move to shapes' tags
    update_components(str(deck), project_dir=str(tmp_path))
    assert get_values() == [("+1.50", 6)]
    pres = Presentation(str(deck))
    pic = pres.get_shape(1, "Picture 1")
    props = pic.find(f"{{{P}}}nvPicPr/{{{P}}}cNvPr")
    assert "title" not in props.attrib
    tag_el = pres._get_shape_tag(1, pic, COMPONENT_TAG)
    assert tag_el.get("val") == "calkit:figures/plot.png?kind=figure"
    assert len(pres.get_linked_shapes()) == 4
    # A title written since is newer, so it wins
    props.set("title", "calkit:figures/other.png?kind=figure")
    assert (
        pres.get_component_tag(1, pic)
        == "calkit:figures/other.png?kind=figure"
    )
    assert pres.record_components()
    assert tag_el.get("val") == "calkit:figures/other.png?kind=figure"
    assert not pres.record_components()
    before = deck.read_bytes()
    update_components(str(deck), project_dir=str(tmp_path))
    assert deck.read_bytes() == before
    # A field's record follows its value
    (tmp_path / "results/stats.json").write_text('{"gain": 12.25}')
    update_components(str(deck), project_dir=str(tmp_path))
    assert get_values() == [("+12.25", 6)]


def test_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    import calkit.core
    import calkit.hub
    from calkit.pptx import Presentation, get_linked_components

    def read_links(path: Path) -> list[str]:
        return [
            s.component.tag
            for s in Presentation(str(path)).get_linked_shapes(
                local=Presentation(str(path)).get_local_projects(str(tmp_path))
            )
        ]

    shutil.copy(
        os.path.join(os.path.dirname(FIXTURE), "components.pptx"),
        tmp_path / "deck.pptx",
    )
    deck = tmp_path / "deck.pptx"
    assert Presentation(str(deck)).get_project() is None
    # A deck records the project it was updated in, once
    pres = Presentation(str(deck))
    assert pres.set_project("calkit://calkit.io/me/proj")
    assert not pres.set_project("calkit://calkit.io/me/proj")
    assert pres.set_project("calkit://calkit.io/me/other")
    pres.save()
    pres = Presentation(str(deck))
    assert pres.get_project() == "calkit://calkit.io/me/other"
    with zipfile.ZipFile(deck) as z:
        assert z.read("docProps/custom.xml").count(b"calkit-project") == 1
        assert b"custom-properties" in z.read("_rels/.rels")
        assert b"/docProps/custom.xml" in z.read("[Content_Types].xml")
    # Updating in a project without an owner and name leaves links
    # relative, and records no project
    shutil.copy(
        os.path.join(os.path.dirname(FIXTURE), "components.pptx"), deck
    )
    (tmp_path / "figures").mkdir()
    (tmp_path / "results").mkdir()
    Image.new("RGB", (600, 200), "orange").save(tmp_path / "figures/plot.png")
    (tmp_path / "results/stats.json").write_text('{"gain": 1.5}')
    (tmp_path / "results/cases.csv").write_bytes(b"a,b\n1,2\n")
    update_components(str(deck), project_dir=str(tmp_path))
    assert Presentation(str(deck)).get_project() is None
    assert all(
        t.startswith("calkit:results/") or t.startswith("calkit:figures/")
        for t in read_links(deck)
    )
    # With them, links name the project, so a copy kept elsewhere still
    # leads back to it
    (tmp_path / "calkit.yaml").write_text("owner: me\nname: proj\n")
    update_components(str(deck), project_dir=str(tmp_path))
    assert Presentation(str(deck)).get_project() == (
        "calkit://calkit.io/me/proj"
    )
    assert read_links(deck) == [
        "calkit://calkit.io/me/proj/figures/plot.png?kind=figure",
        "calkit://calkit.io/me/proj/results/stats.json?kind=value&key=gain"
        "&format=%2B.2f",
        "calkit://calkit.io/me/proj/results/stats.json?kind=value&key=gain"
        "&format=%2B.2f",
        "calkit://calkit.io/me/proj/results/cases.csv?kind=table",
    ]
    filled = deck.read_bytes()
    assert not any(
        changed
        for _, changed in update_components(
            str(deck), project_dir=str(tmp_path)
        )
    )
    assert deck.read_bytes() == filled
    # Committing the files records which commit has them, and an unrelated
    # commit since doesn't change that
    repo = git.Repo.init(tmp_path)
    with repo.config_writer() as config:
        config.set_value("user", "name", "Test")
        config.set_value("user", "email", "test@test.com")
    commits = []
    for path in ["calkit.yaml", "figures", "results", "deck.pptx"]:
        repo.git.add(path)
        repo.git.commit("-m", "Add")
        commits.append(repo.head.commit.hexsha)
        update_components(str(deck), project_dir=str(tmp_path))
    sources = [
        s.source or {} for s in Presentation(str(deck)).get_linked_shapes()
    ]
    assert [(s["commit"], s["dirty"]) for s in sources] == [
        (commits[1], False)
    ] + [(commits[2], False)] * 3
    # In a fork, or after a rename, links to the project the deck was
    # updated in are its own, since it has the commits they're from, and are
    # renamed with it
    (tmp_path / "calkit.yaml").write_text(
        "owner: you\nname: fork\nhub: https://staging.calkit.io\n"
    )
    assert [
        c.path for c in get_linked_components("deck.pptx", str(tmp_path))
    ] == [
        "figures/plot.png",
        "results/stats.json",
        "results/cases.csv",
    ]
    update_components(str(deck), project_dir=str(tmp_path))
    assert Presentation(str(deck)).get_project() == (
        "calkit://staging.calkit.io/you/fork"
    )
    assert read_links(deck)[0] == (
        "calkit://staging.calkit.io/you/fork/figures/plot.png?kind=figure"
    )
    filled_deck = tmp_path / "filled.pptx"
    shutil.copy(deck, filled_deck)
    # A shape linked to another project, e.g., from a slide copied in, is
    # read from that one, not this one, and isn't something the deck here
    # depends on
    bobs = "calkit://calkit.io/bob/other/figures/plot.png?kind=figure"
    pres = Presentation(str(deck))
    pres.link(1, pres.get_shape(1, "Picture 1"), bobs)
    pres.save()
    local_paths = ["results/stats.json", "results/cases.csv"]
    assert [
        c.path for c in get_linked_components("deck.pptx", str(tmp_path))
    ] == local_paths
    assert [c for _, c in Presentation(str(deck)).fill(str(tmp_path))] == [
        False
    ] * 4
    other = tmp_path / "other"
    (other / "figures").mkdir(parents=True)
    (other / "calkit.yaml").write_text("owner: bob\nname: other\n")
    Image.new("RGB", (300, 300), "green").save(other / "figures/plot.png")
    checkouts: list[str] = []
    monkeypatch.setattr(calkit.core, "find_project_dirs", lambda: checkouts)
    monkeypatch.setattr(
        calkit.hub, "get_hub_url", lambda: "https://hub.example.edu"
    )
    (tmp_path / "results/stats.json").write_text('{"gain": 3.5}')
    before = deck.read_bytes()
    with pytest.raises(ValueError, match="bob/other is not on this machine"):
        update_components(str(deck), project_dir=str(tmp_path))
    assert deck.read_bytes() == before
    # Without it, the rest are still updated, if asked to be
    done = update_components(
        str(deck), project_dir=str(tmp_path), skip_errors=True
    )
    assert [c for _, c in done] == [False, True, True, False]
    assert "bob/other" in str(done[0][0].error)
    assert not any(s.error for s, _ in done[1:])
    checkouts.append(str(other))
    done = update_components(str(deck), project_dir=str(tmp_path))
    assert [c for _, c in done] == [True, False, False, False]
    assert Presentation(str(deck)).get_project() == (
        "calkit://staging.calkit.io/you/fork"
    )
    # Each records what its own file was
    shapes = Presentation(str(deck)).get_linked_shapes()
    assert shapes[0].component.tag == bobs
    assert [(s.source or {}).get("sha256") for s in shapes] == [
        hashlib.sha256((folder / path).read_bytes()).hexdigest()
        for folder, path in [
            (other, "figures/plot.png"),
            (tmp_path, "results/stats.json"),
            (tmp_path, "results/stats.json"),
            (tmp_path, "results/cases.csv"),
        ]
    ]
    # What a shape no longer shows is no longer recorded
    pres = Presentation(str(deck))
    pic = pres.get_shape(1, "Picture 1")
    assert list(pres.get_sources(1, pic)) == [bobs]
    pres.link(1, pic, "calkit:figures/plot.png?kind=figure")
    pres.record_components()
    assert pres.get_sources(1, pic) == {}
    # One locked to a version is left as it is, link included, whichever
    # project it's to, and isn't something the deck depends on
    locked = "calkit://calkit.io/bob/other/figures/plot.png?kind=figure&rev=v1"
    pres = Presentation(str(filled_deck))
    pres.link(1, pres.get_shape(1, "Picture 1"), locked)
    pres.save(str(deck))
    Image.new("RGB", (600, 200), "blue").save(tmp_path / "figures/plot.png")
    (tmp_path / "results/stats.json").write_text('{"gain": 1.5}')
    before = Presentation(str(deck)).parts
    done = update_components(str(deck), project_dir=str(tmp_path))
    assert [(s.component.rev, changed) for s, changed in done][0] == (
        "v1",
        False,
    )
    pres = Presentation(str(deck))
    assert pres.parts == before
    assert read_links(deck)[0] == locked
    assert [
        c.path for c in get_linked_components("deck.pptx", str(tmp_path))
    ] == ["results/stats.json", "results/cases.csv"]

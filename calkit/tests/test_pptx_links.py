import io
import os
import shutil
import zipfile
from pathlib import Path

from PIL import Image

from calkit.pptx import A, P, Presentation, _tag, update_components
from calkit.pptx_links import (
    apply_links,
    find_links,
    get_specs,
    match_number,
)
from calkit.presentations import (
    COMPONENT_TAG,
    INLINE_VALUES_TAG,
    Component,
    get_figure_tag,
    is_tag,
    parse_tag,
    read_backup_name,
)

FIXTURE = os.path.join(
    os.path.dirname(__file__), "..", "..", "test", "components.pptx"
)


def make_linkable_project(path: Path) -> Path:
    path.mkdir(exist_ok=True)
    (path / "calkit.yaml").write_text(
        "pipeline:\n  stages:\n    make:\n      kind: python-script\n"
        "      script_path: make.py\n      environment: _system\n"
        "      outputs:\n        - figures/plot.png\n"
        "        - results/stats.json\n        - results/cases.csv\n"
    )
    (path / "figures").mkdir(exist_ok=True)
    (path / "results").mkdir(exist_ok=True)
    image = Image.new("RGB", (600, 200), "orange")
    for x in range(0, 300):
        image.putpixel((x, x % 200), (0, 0, 255))
    image.save(path / "figures/plot.png")
    (path / "results/stats.json").write_text('{"gain": 1.3333, "n": 4}')
    (path / "results/cases.csv").write_text(
        "Case,Gain,Note\nA,1.33,\nB,0.5,low\n"
    )
    deck = path / "deck.pptx"
    shutil.copy(FIXTURE, deck)
    update_components(str(deck), project_dir=str(path))
    return deck


def strip_links(deck: Path) -> None:
    pres = Presentation(str(deck))
    for number in range(1, len(pres.slides) + 1):
        root = pres.xml(pres.slide(number))
        for props in root.iter(_tag(P, "cNvPr")):
            for attr in ("descr", "title"):
                if is_tag((props.get(attr) or "").split("\n")[0]):
                    props.attrib.pop(attr)
            # Named as it was before it was linked
            tag = read_backup_name(props.get("name", ""))
            if tag is not None:
                kind = {"figure": "Picture", "table": "Table"}.get(
                    parse_tag(tag).kind, "TextBox"
                )
                props.set("name", f"{kind} {int(props.get('id', '')) - 1}")
        for para in root.iter(_tag(A, "p")):
            for el in para:
                if el.tag == _tag(A, "fld") and is_tag(el.get("type")):
                    el.tag = _tag(A, "r")
                    el.attrib.clear()
        for shape in pres.get_shapes(number):
            for name in (COMPONENT_TAG, INLINE_VALUES_TAG):
                pres._set_shape_tag(number, shape, name, None)
    pres.save()


def get_links(deck: Path) -> list[tuple]:
    return [
        (s.slide, s.name, s.component.tag, s.inline)
        for s in Presentation(str(deck)).get_linked_shapes()
    ]


def test_get_specs_and_match_number():
    assert get_specs("0.45") == [".2f", ".2r"]
    assert get_specs("+1.3") == ["+.1f", "+.2r"]
    assert get_specs("12,346") == [",.0f", ",.5r"]
    assert get_specs("870") == [".0f", ".3r", ".2r"]
    assert get_specs("45.4", percent=True) == [".1%"]
    values = {("r.json", "cp"): 0.4537, ("r.json", "p"): 868.37}
    assert match_number("0.45", False, values) == [
        Component("value", "r.json", "cp", ".2f")
    ]
    assert match_number("45.4", True, values) == [
        Component("value", "r.json", "cp", ".1%")
    ]
    # Significant figures where decimals can't write it
    assert match_number("870", False, values) == [
        Component("value", "r.json", "p", ".2r")
    ]
    assert match_number("−0.45", False, {("r.json", "x"): -0.4537}) == [
        Component("value", "r.json", "x", ".2f")
    ]
    # A number that says too little to match, or matches nothing
    assert match_number("4", False, {("r.json", "n"): 4}) == []
    assert match_number("0.46", False, values) == []


def test_find_and_apply_links(tmp_path):
    project = tmp_path / "proj"
    deck = make_linkable_project(project)
    linked = get_links(deck)
    assert len(linked) == 4
    strip_links(deck)
    assert get_links(deck) == []
    found = find_links(str(deck), project_dir=str(project))
    assert [
        (s.slide, s.shape, s.kind, s.match, s.text, s.start, s.ambiguous)
        for s in found
    ] == [
        (1, "Picture 1", "figure", "exact", None, None, False),
        (1, "TextBox 2", "value", "formatted", None, None, False),
        (1, "TextBox 4", "value", "formatted", "+1.33", 6, False),
        (2, "Table 1", "table", "cells", None, None, False),
    ]
    assert found[2].candidates == [
        Component("value", "results/stats.json", "gain", "+.2f")
    ]
    assert found[0].to_dict()["candidates"][0]["tag"] == (
        get_figure_tag("figures/plot.png")
    )
    done = apply_links(str(deck), found)
    assert len(done) == 4
    assert get_links(deck) == linked
    assert find_links(str(deck), project_dir=str(project)) == []
    # In a project with an owner and name, links name it, and a deck
    # linked to it is read as its own
    strip_links(deck)
    calkit_yaml = project / "calkit.yaml"
    calkit_yaml.write_text("owner: me\nname: proj\n" + calkit_yaml.read_text())
    found = find_links(str(deck), project_dir=str(project))
    assert found[0].to_dict()["candidates"][0]["tag"] == (
        "calkit://calkit.io/me/proj/figures/plot.png?kind=figure"
    )
    assert len(apply_links(str(deck), found, project_dir=str(project))) == 4
    assert find_links(str(deck), project_dir=str(project)) == []


def test_find_links_similar_and_ambiguous(tmp_path):
    project = tmp_path / "proj"
    deck = make_linkable_project(project)
    strip_links(deck)
    # A picture PowerPoint recompressed still matches, as similar
    with zipfile.ZipFile(deck) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    media = next(n for n in parts if n.startswith("ppt/media/"))
    image = Image.open(io.BytesIO(parts[media])).convert("RGB")
    image.putpixel((599, 199), (250, 160, 0))
    buf = io.BytesIO()
    image.save(buf, format="PNG", compress_level=1)
    parts[media] = buf.getvalue()
    with zipfile.ZipFile(deck, "w") as z:
        for name, data in parts.items():
            z.writestr(name, data)
    found = find_links(str(deck), project_dir=str(project))
    assert (found[0].kind, found[0].match) == ("figure", "similar")
    # Two figures with the same image are both listed, and neither linked
    shutil.copy(project / "figures/plot.png", project / "figures/copy.png")
    calkit_yaml = project / "calkit.yaml"
    calkit_yaml.write_text(
        calkit_yaml.read_text().replace(
            "        - figures/plot.png\n",
            "        - figures/plot.png\n        - figures/copy.png\n",
        )
    )
    found = find_links(str(deck), project_dir=str(project))
    assert found[0].ambiguous
    assert [c.path for c in found[0].candidates] == [
        "figures/copy.png",
        "figures/plot.png",
    ]
    done = apply_links(str(deck), found)
    assert found[0] not in done and len(done) == 3
    # Unless one is picked
    found = find_links(str(deck), project_dir=str(project))
    done = apply_links(str(deck), found, choices={0: 0})
    assert len(done) == 1
    assert get_links(deck)[0][2] == get_figure_tag("figures/copy.png")

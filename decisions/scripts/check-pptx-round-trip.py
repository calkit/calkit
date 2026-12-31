"""Check what's left of a PowerPoint deck's links to its project after
LibreOffice opens and saves it, and whether lost ones can be found again.

Uses the PowerPoint example's talk, which shows a figure and a table, a
value alone in a text box, one in a sentence, and a composite figure, each
linked in a hidden shape tag, or for the one in a sentence, a field.

A copy has each linked shape's link put everywhere else it could go too:
its alt text title and description, and its name, as the selection pane
shows it. Another copy is saved as it is, and 'calkit office connect-pptx'
is asked what its shapes show, first with the project as it was when the
deck was last updated, then with every file the deck shows changed. A third
is saved by Calkit first, which backs links up in shapes' names.

LibreOffice is Calkit's image, so its version is the same anywhere.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from calkit.pptx import A, LinkedShape, P, Presentation, _tag
from calkit.pptx_links import find_links

parser = argparse.ArgumentParser()
parser.add_argument("--example", default="../examples/powerpoint")
parser.add_argument("--image", default="ghcr.io/calkit/libreoffice:0.1.0")
parser.add_argument("--out", required=True)
args = parser.parse_args()
DECK = "presentations/talk.pptx"


def run_soffice(folder: str, *soffice_args: str) -> str:
    return subprocess.run(
        ["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}"]
        + ["-v", f"{folder}:/work", "-w", "/work"]
        + ["--entrypoint", "soffice", args.image]
        + ["-env:UserInstallation=file:///tmp/profile", *soffice_args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def get_shape_kind(linked: LinkedShape) -> str:
    if linked.inline:
        return "sentence"
    return {"figure": "picture", "value": "text_box"}.get(
        linked.component.kind, linked.component.kind
    )


def get_props(shape: ET.Element) -> ET.Element:
    props = shape.find(f"./*/{_tag(P, 'cNvPr')}")
    assert props is not None
    return props


def get_links(path: str) -> set[tuple[int, str, str]]:
    return {
        (s.slide, s.name, s.component.tag)
        for s in Presentation(path).get_linked_shapes()
    }


def count_restored(
    path: str, project_dir: str, links: set[tuple[int, str, str]]
) -> dict[str, int]:
    found = find_links(path, project_dir=project_dir)
    matched = {
        (s.slide, s.shape, s.candidates[0].tag)
        for s in found
        if not s.ambiguous
    }
    return {
        "links": len(links),
        "restored": len(matched & links),
        # Connected to something other than what it was linked to
        "wrong": len(matched - links),
        "ambiguous": sum(s.ambiguous for s in found),
    }


with tempfile.TemporaryDirectory() as tmp:
    project_dir = os.path.join(tmp, "project")
    for name in subprocess.check_output(
        ["git", "ls-files"], cwd=args.example, text=True
    ).splitlines():
        dest = os.path.join(project_dir, name)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy(os.path.join(args.example, name), dest)
    plain = os.path.join(tmp, "plain.pptx")
    marked = os.path.join(tmp, "marked.pptx")
    shutil.copy(os.path.join(project_dir, DECK), plain)
    links = get_links(plain)
    # The link in every other place on the shape, written straight to the
    # XML, since saving the deck would move one in a title to the tag
    pres = Presentation(plain)
    kinds: dict[str, tuple[int, int, str]] = {}
    for linked in pres.get_linked_shapes():
        shapes = pres.get_shapes(linked.slide)
        i = next(i for i, s in enumerate(shapes) if s is linked.shape)
        kinds.setdefault(
            get_shape_kind(linked), (linked.slide, i, linked.component.tag)
        )
    pres = Presentation(plain)
    for number, i, tag in kinds.values():
        props = get_props(pres.get_shapes(number)[i])
        for attr in ["title", "descr", "name"]:
            props.set(attr, tag)
    pres.record_components = lambda: False  # type: ignore[method-assign]
    pres.save(marked)
    backed_up = os.path.join(tmp, "backed-up.pptx")
    Presentation(plain).save(backed_up)
    assert {tag for *_, tag in get_links(backed_up)} == {
        tag for *_, tag in links
    }
    # Every place has it before, so one that's gone after was dropped
    os.makedirs(os.path.join(tmp, "out"))
    run_soffice(
        tmp,
        *["--headless", "--convert-to", "pptx", "--outdir", "out"],
        *["plain.pptx", "marked.pptx", "backed-up.pptx"],
    )

    def get_kept(path: str) -> dict[str, dict[str, bool]]:
        pres = Presentation(path)
        kept = {}
        for kind, (number, i, tag) in kinds.items():
            shape = pres.get_shapes(number)[i]
            props = get_props(shape)
            tags = pres.get_shape_tags(number, shape)
            kept[kind] = {
                "tag": tags is not None and len(tags) > 0,
                "field": any(
                    f.get("type") == tag for f in shape.iter(_tag(A, "fld"))
                ),
                "alt_text_title": props.get("title") == tag,
                "alt_text_description": props.get("descr") == tag,
                "name": props.get("name") == tag,
            }
        return kept

    before, after = [
        get_kept(p) for p in [marked, os.path.join(tmp, "out", "marked.pptx")]
    ]
    for kind, places in before.items():
        assert all(v for p, v in places.items() if p != "field"), places
        assert places["field"] == (kind == "sentence"), places
        if kind != "sentence":
            after[kind].pop("field")
    saved = os.path.join(tmp, "out", "plain.pptx")
    n_links_after = len(get_links(saved))
    from_names = {
        tag
        for *_, tag in get_links(os.path.join(tmp, "out", "backed-up.pptx"))
    }
    assert from_names <= {tag for *_, tag in links}
    project_kept = (
        Presentation(saved).get_project() == Presentation(plain).get_project()
    )
    restored = {"unchanged": count_restored(saved, project_dir, links)}
    # Every file the deck shows changes, as if the pipeline had run since
    summary_path = Path(project_dir, "results/summary.json")
    summary = json.loads(summary_path.read_text())
    summary_path.write_text(
        json.dumps({k: v * 1.3 for k, v in summary.items()})
    )
    runs_path = Path(project_dir, "results/runs.csv")
    header, *rows = runs_path.read_text().splitlines()
    runs_path.write_text(
        "\n".join([header] + [re.sub(r"\d(?=,|$)", "7", r) for r in rows])
        + "\n"
    )
    for figure in ["figures/cp-curve.png", "figures/composite.png"]:
        shutil.copy(
            os.path.join(project_dir, "figures/wake-profile.png"),
            os.path.join(project_dir, figure),
        )
    restored["changed"] = count_restored(saved, project_dir, links)
    version = run_soffice(tmp, "--version").split()[1]
result = {
    "libreoffice": version,
    "image": args.image,
    "links_before": len(links),
    "links_after": n_links_after,
    "links_after_with_backup": len(from_names),
    "project_kept": project_kept,
    "kept": after,
    "kept_on_all": {
        place: all(places[place] for places in after.values())
        for place in ["tag", "alt_text_title", "alt_text_description", "name"]
    },
    "restored": restored,
}
os.makedirs(os.path.dirname(args.out), exist_ok=True)
with open(args.out, "w") as f:
    json.dump(result, f, indent=2)
    f.write("\n")

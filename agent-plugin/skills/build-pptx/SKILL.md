---
name: build-pptx
description: Build a PowerPoint deck from a Calkit project's figures, values,
  and tables, each linked to the file it shows so the deck stays current, with
  a stage exporting it to PDF. Use when the user invokes `/calkit:build-pptx`,
  or asks for slides, a deck, or a PowerPoint presentation of a project's
  results. Not for Google Slides, or slides written in LaTeX, Quarto, or
  Markdown.
---

<!-- TODO: needs human review -->

# Build a PowerPoint deck from a project

The person wants slides about the project's results that they can edit in
PowerPoint, e.g., for a talk, a sponsor, or a lab meeting. The job is a first
draft whose every figure, number, and table is linked to the pipeline output
it shows, so updating or exporting the deck always shows the latest. After the
draft, the deck is theirs: they edit it in PowerPoint, and nothing regenerates
it.

## How linking works

A shape is linked when its alt text title is a Calkit link: a URI of
`calkit:`, a path from the project root, and URL-encoded settings, starting
with the kind of component, which has to suit the shape:

| Shape                         | Link                                                         |
| ----------------------------- | ------------------------------------------------------------ |
| Picture (PNG, JPEG, GIF, PDF) | `calkit:figures/gain.png?kind=figure`                        |
| Text box, whole text a value  | `calkit:results/gain.json?kind=value&key=pct&format=%2B.2f`  |
| Table, filled from CSV or TSV | `calkit:results/monthly.csv?kind=table`                      |
| Table, each key beside value  | `calkit:results/gain.json?kind=values`                       |
| Value inside a sentence       | `{{calkit:results/gain.json?kind=value&key=pct&format=.2f}}` |

A value names a JSON, YAML, or TOML file, a `key` (dots reach into nested
values), and optionally a `format`: a Python format spec, `.2r` for
significant figures, `.2m` for scientific notation, or a template, e.g.,
`{value:.1f} m/s`. Values show each key of a results file beside its value,
or of the values nested at their `key`. Anything `calkit.yaml` names, e.g.,
a figure, table, result, or value, is linked by name instead of path, never
both, and by the kind it's declared as, e.g., `calkit:?kind=result&name=gain`
or `calkit:?kind=value&name=slope` (a named value takes no key). A result can
be a set of values, shown in a table, or one value, shown in text with an
optional `format`; a `key` picks one from a set, e.g.,
`calkit:?kind=result&name=gain&key=pct&format=.1f`.
Build links with `urllib.parse.urlencode`, as below, rather than by hand.
Leave the alt text description for a description of the shape for people.

Write links this short way. `calkit office update-pptx` rewrites them to
name the project's hub, owner, and name, e.g.,
`calkit://calkit.io/alice/sales/figures/gain.png?kind=figure`, if
`calkit.yaml` has an owner and name, so they lead back to the project from
a copy of the deck kept anywhere.

A value inside a sentence is typed in double braces in the text itself, and
becomes a field showing the value when the deck is updated. `calkit office
update-pptx` puts the latest of each in place, keeping each shape's
position, width, and style, and a `pptx-export` stage does the same before
exporting, with the linked files as its inputs.

<!-- TODO: needs human review -->

If the person already has a deck with figures pasted in and numbers typed,
connect it rather than rebuilding it: close it in PowerPoint, run
`calkit office connect-pptx <deck>`, and check what it lists. It connects
pictures, tables, and numbers matching the project's files with `--yes`, and
lists, but never connects, any matching more than one file; ask the person
which is meant.

## 1. Find what to show

Read `calkit.yaml`: its `figures`, `results`, `questions` and their answers,
and the pipeline's outputs. Ask the person, if they haven't said:

- who it's for and what they should take away,
- what period or scope it covers,
- how long it should be, and whether they have a template, e.g., a `.potx`
  or a deck in their organization's style, to start from.

Show only what the pipeline makes. If a slide needs a figure, number, or table
that no stage makes, add a stage for it, e.g., with the `add-pipeline-stage`
skill, and run it. Never paste in an image or type a number by hand that a
result could supply, since that's the copy that goes stale.

Figures must be PNG, JPEG, GIF, or PDF. If a figure is only an SVG, have its
script also save a PNG, or add an export stage for one.

## 2. Build the first draft

The deck is a source people edit, so it's committed to Git, e.g., at
`slides/<name>.pptx`, and it's not a stage output: a stage regenerating it
would overwrite their edits. Build the draft once, with a script kept out of
the project, e.g., in a temporary directory, using python-pptx:

```sh
uv run --with python-pptx python build_deck.py
```

```python
import csv
from urllib.parse import quote, urlencode

from pptx import Presentation
from pptx.util import Inches, Pt


def tag(path: str, kind: str, **settings: str) -> str:
    """A Calkit link to a project file, e.g., with a key and format."""
    return "calkit:" + quote(path) + "?" + urlencode({"kind": kind} | settings)


def link(shape, link: str) -> None:
    """Make a Calkit link a shape's alt text title."""
    shape._element.xpath("./*/p:cNvPr")[0].set("title", link)


# The person's template, or Presentation() for python-pptx's 4:3 one
prs = Presentation("template.pptx")
layout = prs.slide_layouts[5]  # A title-only layout

# A figure, inserted as itself, then linked
slide = prs.slides.add_slide(layout)
slide.shapes.title.text = "Gain by month"
pic = slide.shapes.add_picture(
    "figures/monthly-gain.png", Inches(0.5), Inches(1.5), width=Inches(6)
)
link(pic, tag("figures/monthly-gain.png", "figure"))

# A headline value, and one inside a sentence
box = slide.shapes.add_textbox(
    Inches(6.8), Inches(1.6), Inches(2.8), Inches(1)
)
box.text_frame.text = "0.00"
box.text_frame.paragraphs[0].runs[0].font.size = Pt(40)
link(box, tag("results/gain.json", "value", key="pct", format="+.2f"))
note = slide.shapes.add_textbox(Inches(6.8), Inches(3), Inches(2.8), Inches(2))
note.text_frame.word_wrap = True
mwh = tag("results/gain.json", "value", key="mwh", format=",.0f")
note.text_frame.text = f"That's {{{{{mwh}}}}} MWh since March."

# A table, sized from the CSV it shows
with open("results/monthly.csv", newline="") as f:
    rows = list(csv.reader(f))
slide = prs.slides.add_slide(layout)
slide.shapes.title.text = "Monthly results"
table = slide.shapes.add_table(
    len(rows),
    len(rows[0]),
    Inches(0.5),
    Inches(1.5),
    Inches(9),
    Inches(0.4) * len(rows),
)
for r, row in enumerate(rows):
    for c, text in enumerate(row):
        table.table.cell(r, c).text = text
link(table, tag("results/monthly.csv", "table"))

prs.save("slides/progress.pptx")
```

Write the words on the slides yourself only as a draft for the person to
rewrite, and keep each claim true for any value it links to, e.g., don't
write "more than doubled" next to a linked value that could change.

## 3. Update and check it

```sh
calkit office update-pptx slides/progress.pptx
```

It lists each linked shape it updated, and fails naming the slide and shape
of a link it can't fill, e.g., a missing file or key. Fix every failure.

## 4. Export it in the pipeline

Add a stage to `calkit.yaml`:

```yaml
export-progress:
  kind: pptx-export
  source_path: slides/progress.pptx
  outputs:
    - slides/progress.pdf
```

Its linked files are its inputs, read from the deck, so don't list them.
Run it with `calkit run export-progress`, then render the PDF's pages to
images and look at every one: text overflowing its box, a figure taller than
its slide, or a table running off the bottom all need fixing in the deck.

## 5. Hand it over

Commit the deck and `calkit.yaml`. Tell the person:

- the deck is theirs to edit in PowerPoint, which keeps its links,
- updating the deck moves the links from alt text titles into hidden shape
  tags, leaving alt text for people, and the Calkit add-in shows what each
  shape is linked to and adds more,
- `calkit office update-pptx <deck>` updates it, with the deck closed, and
  `calkit run` exports the PDF with the latest results.

Once they've edited it, change the deck only in place, e.g., with
python-pptx on the saved file, never by running the draft script again.

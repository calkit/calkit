# PowerPoint example

<!-- TODO: needs human review -->

Figures, values, and a table from a pipeline, linked into PowerPoint files
so they stay up to date.
It covers the two ways a deck is used in a project:

- **A composite figure**, `figures/composite.pptx`:
  a slide the size of a figure, laying out two plots, panel labels, and an
  annotation whose numbers come from the analysis.
  The `export-composite` stage exports it, cropped to what's drawn,
  as `figures/composite.pdf` for the paper and `figures/composite.png`
  for the talk.
- **A presentation**, `presentations/talk.pptx`:
  a talk showing a plot, a headline value, a value in a sentence, a table,
  and the composite figure.
  The `export-talk` stage exports the whole deck as
  `presentations/talk.pdf`.

## How the links got in

<!-- TODO: needs human review -->

These decks were drafted by an AI agent from the project's outputs,
then they're edited by hand like any other deck.
Nobody types a link.
To add figures, values, and tables to a deck:

- **With the Calkit add-in for PowerPoint**,
  open its task pane, pick a figure, value, or table from the project,
  and select **Insert**,
  with an empty placeholder selected to fill it.
  For a value in a sentence, put the cursor in the text and select
  **In text**.
- **After the fact**, for a deck with plots pasted in and numbers typed,
  select **Find components** in the add-in,
  or close the deck and run `calkit office connect-pptx` on it,
  which finds what matches the project's files and links it.
- **With an agent**, e.g., Claude Code with the Calkit plugin,
  ask for slides of the results, or run `/calkit:build-pptx`.
  It lays out a deck whose shapes are linked to what they show,
  and adds a stage to export it.

Either way, each linked shape is marked in a hidden tag
with a link naming this project, the file, and what it shows,
e.g.,
`calkit://calkit.io/calkit/example-powerpoint/figures/cp-curve.png?kind=figure`
for a picture,
`calkit://calkit.io/calkit/example-powerpoint/results/summary.json?kind=value&key=cp_max&format=.2f`
for a value, or
`calkit://calkit.io/calkit/example-powerpoint/results/runs.csv?kind=table`
for a table,
and a value in a sentence is a field PowerPoint shows as the value.
See [the docs](https://docs.calkit.org/powerpoint/) for more.

## Running it

Run the pipeline:

```sh
calkit run
```

It runs the analysis, fills the decks' links in copies, exports them with
LibreOffice in Docker, then builds `paper/main.pdf` with the composite
figure.
Change `scripts/analyze.py` and run it again to see the figure, the talk,
and the paper all follow.

To edit a deck with its links in view, open it in PowerPoint with the
Calkit add-in, or update its links in place with:

```sh
calkit office update-pptx presentations/talk.pptx
```

## Starting a project from this example

```sh
calkit new project my-project --from calkit/calkit/examples/powerpoint
```

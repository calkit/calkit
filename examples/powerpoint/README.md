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

Each linked shape has a `calkit:` link as the first line of its alt text,
e.g., `calkit:figures/cp-curve.png` for a picture,
`calkit:results/summary.json#cp_max:.2f` for a value, or
`calkit:results/runs.csv` for a table.
A value in a sentence is typed in braces,
e.g., `{{calkit:results/summary.json#tsr_opt:.1f}}`.
See [the docs](https://docs.calkit.org/powerpoint/) for more.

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

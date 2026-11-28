# Documents and presentations

<!-- TODO: needs human review -->

Calkit builds papers, reports, and slides as pipeline stages,
so they stay current with the results they show.
The pages in this section cover each tool:
[LaTeX](../latex.md), with [Overleaf](../overleaf.md) and a
[round trip through Word](../tutorials/latex-word.md),
[Quarto](../quarto.md),
and [Office](../tutorials/office.md).
This page covers what they share, and where they differ.

## Citing project components

<!-- TODO: needs human review -->

LaTeX, Quarto, and Markdown documents cite values from results files by
their path in the project with the same `ckvalue` vocabulary:
`\ckvalue` in [LaTeX](../latex.md#including-project-components),
the `ckvalue` shortcode in [Quarto](../quarto.md#values-from-the-pipeline),
and value markers in [Markdown](../pipeline/markdown.md#values),
with `ckrefval` for values quoted from references.
LaTeX also includes figures, tables, and other LaTeX by path with
`\ckfigure`, `\cktable`, and `\ckinclude`.

## Dependencies

<!-- TODO: needs human review -->

A LaTeX or Quarto document's stage depends on what it cites,
found by reading it,
so `calkit run` builds it after the stages that produce those,
and again whenever one changes.
A Word document's stage depends on the document and the inputs declared
for it.

## Environments

<!-- TODO: needs human review -->

LaTeX and Quarto documents build in the project's
[environments](../environments.md),
e.g., a TeX Live environment, or one providing Quarto,
so every machine builds them the same way.
Word documents are converted with Word on this machine.
PowerPoint decks are exported with LibreOffice or PowerPoint,
from this machine by default, or LibreOffice in a Docker environment.

## Checks

<!-- TODO: needs human review -->

`calkit check references` checks that the
[references](../references.md) a document cites are real,
and `calkit check repro -c numbers` lists numbers typed into a document
that look like results but have nothing recorded behind them.

## Building documents

<!-- TODO: needs human review -->

Each tool has its own commands, e.g.:

```sh
calkit latex build paper/main.tex
calkit quarto render report.qmd
calkit office word-to-pdf letter.docx
calkit export pptx slides.pptx -o slides.pdf
```

A LaTeX or Quarto document a pipeline stage builds is built as that stage
does, in its environment and with its options, unless an environment is
given.
See the [CLI reference](../cli-reference.md) for each tool's commands and
their options.

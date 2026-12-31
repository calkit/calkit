# Documents and presentations

<!-- TODO: needs human review -->

Calkit builds papers, reports, and slides as pipeline stages,
so they stay current with the results they show.
The pages in this section cover each tool:
[LaTeX](../latex.md), with [Overleaf](../overleaf.md) and a
[round trip through Word](../tutorials/latex-word.md),
[Quarto](../quarto.md), [MyST](../myst.md), [Typst](../typst.md),
[Office](../tutorials/office.md),
and [PowerPoint](../powerpoint.md).
This page covers what they share, and where they differ.

## Finding documents

<!-- TODO: needs human review -->

Calkit finds a project's documents without them being listed in `calkit.yaml`:
the source of each stage that builds a document,
e.g., `paper/main.tex` for a LaTeX stage,
Markdown and Quarto files in a `docs`, `documentation`, or `notes` folder,
and the project's README.
Each takes its title from the document itself,
e.g., `\title{}` in LaTeX or `title` in front matter.

List a document under `documents` in `calkit.yaml` to give it a description,
or when nothing above finds it, e.g., Markdown elsewhere with no stage.
Labeling a document a publication or presentation,
with `calkit new publication` or `calkit new presentation`,
or Label as on the hub,
lists it under `publications` or `presentations` with its type.
A document a stage builds into one file is listed by that file,
the one it'd be exported as, e.g., `paper/main.pdf`,
with the stage that builds it;
one built into a site, e.g., with Quarto or MyST, is listed by its source.

## Editing and suggesting

<!-- TODO: needs human review -->

Quarto, Typst, MyST, and Markdown documents can be edited in the hub.
Unsaved edits are kept in the browser between visits.

Collaborators who can write to the project are editing:
they save to its default branch.
They can switch to suggesting from the editor's toolbar.
Anyone else asked to suggest changes is suggesting:
they save to a suggestion, a branch of their own,
which they can pull the default branch into when it has changes
they don't have.
Comments made in the editor go in the suggestion too,
since they're kept in the document's source.
When they're done, **Submit** opens a pull request for you to review and
merge.

To ask someone for comments, suggestions, or edits,
select **Share** in the viewer or editor.
See [collaboration](../collaboration/index.md) for examples.

## Including project components

<!-- TODO: needs human review -->

LaTeX, Quarto, MyST, Typst, and Markdown documents include values from results
files by their path in the project with the same `ckvalue` vocabulary:
`\ckvalue` in [LaTeX](../latex.md#including-project-components),
the `ckvalue` shortcode in [Quarto](../quarto.md#values-from-the-pipeline),
the `{ckvalue}` role in
[MyST](../myst.md#figures-tables-files-and-values-from-the-pipeline),
`#ckvalue` in [Typst](../typst.md#values-figures-and-tables-from-the-pipeline),
and value markers in [Markdown](../pipeline/markdown.md#values),
with `ckrefval` for values quoted from references.
LaTeX, Quarto, MyST, and Typst also include figures, tables,
and other files by path with `ckfigure`, `cktable`, and `ckinclude`.

## Dependencies

<!-- TODO: needs human review -->

A LaTeX, Quarto, MyST, or Typst document's stage depends on what it includes,
found by reading it,
so `calkit run` builds it after the stages that produce those,
and again whenever one changes.
A Word document's stage depends on the document and the inputs declared
for it.
A PowerPoint deck's export stage depends on the files its shapes are
[linked to](../powerpoint.md#including-project-components),
also found by reading it.

## Environments

<!-- TODO: needs human review -->

LaTeX, Quarto, and Typst documents build in the project's
[environments](../environments.md),
e.g., a TeX Live environment, or one providing Quarto or Typst,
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

<!-- TODO: needs human review -->

`calkit check document values` checks that every value in a LaTeX document
has a defined origin, i.e., is read from a file or a reference rather than
typed, or is marked to ignore.
`calkit fix document values` goes through those that don't;
see [checking document values](../latex.md#checking-document-values).

## Building documents

<!-- TODO: needs human review -->

A document is built by the pipeline stage for it, with `calkit run`,
in the stage's environment and with its options,
so it's built again whenever what it shows changes.
To build only one, e.g., `report`, run `calkit run report`.
A LaTeX document can also be built on its own with `calkit latex build`,
which builds it as its stage does unless an environment is given,
and Word documents and PowerPoint decks with `calkit office word-to-pdf`
and `calkit export pptx`.
See the [CLI reference](../cli-reference.md) for their options.

<!-- TODO: needs human review -->

To send a built document to someone along with what made it,
embed a [kit](../kits.md) in a copy of its PDF or HTML,
e.g., with `calkit new kit paper/main.pdf`.

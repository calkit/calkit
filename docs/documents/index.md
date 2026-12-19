# Documents and presentations

<!-- TODO: needs human review -->

Calkit builds papers, reports, and slides as pipeline stages,
so they stay current with the results they show.
The pages in this section cover each tool:
[LaTeX](../latex.md), with [Overleaf](../overleaf.md) and a
[round trip through Word](../tutorials/latex-word.md),
[Quarto](../quarto.md), [Typst](../typst.md),
and [Office](../tutorials/office.md).
This page covers what they share, and where they differ.

## Finding documents

<!-- TODO: needs human review -->

Calkit finds a project's documents without them being listed in `calkit.yaml`:
the source of each stage that builds a document,
e.g., `paper/paper.tex` for a LaTeX stage,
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
the one it'd be exported as, e.g., `paper/paper.pdf`,
with the stage that builds it;
one built into a site, e.g., with Quarto or MyST, is listed by its source.

## Editing sessions

<!-- TODO: needs human review -->

Anyone with the link to a public project can open its Quarto, Typst, MyST,
and Markdown documents in the hub's editor, without signing in.
Saving asks them to sign in and brings them back with their edits.
Collaborators who can write to the project save to its default branch.
Everyone else saves to a session of their own,
a branch with a pull request for you to review and merge,
and can pull the default branch into it when it has changes they don't
have.

By default, a session goes in a fork of the project's repo
in the editor's own GitHub account,
so your GitHub Actions treat it like any outsider's pull request,
without your repo's secrets.
This needs them to sign in with GitHub.
To let someone without a GitHub account save,
add them as a collaborator, or send them an invite link,
with Session access.
Their sessions then go on a branch in your repo,
which Calkit's GitHub App pushes,
so your GitHub Actions run their edits with your repo's secrets:
only give Session access to people you trust.

## Citing project components

<!-- TODO: needs human review -->

LaTeX, Quarto, Typst, and Markdown documents cite values from results
files by their path in the project with the same `ckvalue` vocabulary:
`\ckvalue` in [LaTeX](../latex.md#including-project-components),
the `ckvalue` shortcode in [Quarto](../quarto.md#values-from-the-pipeline),
`#ckvalue` in [Typst](../typst.md#values-figures-and-tables-from-the-pipeline),
and value markers in [Markdown](../pipeline/markdown.md#values),
with `ckrefval` for values quoted from references.
LaTeX also includes figures, tables, and other LaTeX by path with
`\ckfigure`, `\cktable`, and `\ckinclude`.

## Dependencies

<!-- TODO: needs human review -->

A LaTeX, Quarto, or Typst document's stage depends on what it cites,
found by reading it,
so `calkit run` builds it after the stages that produce those,
and again whenever one changes.
A Word document's stage depends on the document and the inputs declared
for it.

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

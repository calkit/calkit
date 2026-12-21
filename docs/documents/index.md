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

## Editing and suggesting

<!-- TODO: needs human review -->

Anyone with the link to a public project can open its Quarto, Typst, MyST,
and Markdown documents in the hub's editor, without signing in.
Unsaved edits are kept in the browser between visits.

Collaborators who can write to the project are editing:
they save to its default branch.
They can switch to suggesting from the editor's toolbar.
Everyone else is suggesting:
they save to a suggestion, a branch of their own,
which they can pull the default branch into when it has changes
they don't have.
Comments made in the editor go in the suggestion too,
since they're kept in the document's source.
When they're done, Submit opens a pull request for you to review and merge.

See [collaboration](../collaboration.md) for how people in each role
work together.
To ask someone for comments, suggestions, or edits,
select **Share** in the editor, or **New request** on the project's
Collaboration page.
Send the request to a Calkit user, who's notified,
to an email, or make a link,
and say who can answer it:

- Anyone with the link, without signing in, only to comment or view.
  They can give a name, which shows as not signed in,
  and an email, which only you see.
- Anyone signed in to Calkit.
- Someone signed in with the email you sent it to.

On a public project, someone asked to comment or suggest
by either of the last two can start before signing in,
and signs in, or makes an account, when they submit,
coming back to what they wrote.

Changes go on a branch in your repo,
which Calkit's GitHub App pushes,
so once submitted, your GitHub Actions run them with your repo's secrets.
A request to edit lets them save straight to the default branch.

Asking someone to comment opens the document for them to read.
Their comments wait on the hub, out of your project,
until you accept them in the document viewer,
which writes them into its source in one commit,
or reject them.
Accepting a request on a private project lets them read it.
To invite someone to collaborate,
ask them to view or edit the whole project,
which lets them read or write to it once they accept.

Without being asked, only people signed in with GitHub
can suggest changes, in their own forks,
so your GitHub Actions treat them like any outsider's pull request,
without your repo's secrets.
To let them comment or suggest changes in the hub without asking each one,
open the project to them on its Collaboration page.
They still sign in with GitHub, and their changes go in their own forks,
since anyone could make them.

Your Collaboration page lists, across projects,
what's waiting on you first, e.g., requests sent to you, soonest due first,
and others' suggestions and comments to review,
then requests you sent.
A project's Collaboration page lists its requests and suggestions,
numbered, where each is archived once its work is done,
e.g., its pull request merged or closed.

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

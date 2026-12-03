# Design notes: documents and what they show

<!-- prettier-ignore -->
!!! note
    This document was written by Anthropic's Claude Code from discussions
    with Pete.

<!-- TODO: needs human review -->

How documents, e.g., LaTeX, Markdown, Quarto, and MyST, reach the figures
and files they show, and the sources those come from.
Not user-facing.

## Two contexts, soft switches

A project has different contexts:
making figures, e.g., in a script or a Google drawing,
and editing the document that shows them.
Literate programming puts them in one file,
which overloads whoever works on it with all of its context at once.
Calkit keeps them apart,
and makes switching between them cheap:
from a figure in a document,
open its source, e.g., the drawing, edit it,
and come back to find the document's copy already updated.

## Paths

A path in a directive or option uses the same base as the image path
beside it, since the two sit on adjacent lines and reading them
differently invites mistakes.
The base differs by document system:

- **LaTeX: the project root.**
  A LaTeX document is a bit of a subproject, e.g., `paper/`,
  with its figures made elsewhere, e.g., in `figures/`,
  and its folder is often synced as a whole, e.g., to Overleaf,
  or edited on its own.
  So `\ckfigure{figures/setup.pdf}` names a project path,
  and Calkit copies the figure into the document's folder,
  which replaces a `map-paths` stage.
  `\ckvalue` paths are project paths too.
- **Markdown, Quarto, and MyST: the document.**
  These aren't synced elsewhere as a folder,
  so their image paths are relative to the document, as their renderers
  expect, and so are Calkit's.
  Quarto's leading `/` for the project root works too.

Stages generated from a document always store project paths.

## Option names

Options on a document's own syntax use the casing typical of its
language, e.g., kebab-case keys in LaTeX keyval options, Quarto
attributes, and MyST directive options,
e.g., `google-drawings=...`.

Options and directives are declarative: they say where a figure comes
from, e.g., `\ckfigure[google-slides=figures/slides.gslides]{...}`,
and its extension says the format.
Stage kinds are actions, so they say what's done, e.g.,
`google-slides-export`.

## Sources outside the project

Some files only exist in a web app, e.g., Google Slides, Drawings, Docs,
and Sheets.
People see their project as one collection,
whether a file is kept in Git, DVC, Google, or Overleaf,
so a source like that should be shown with the project's files,
reachable from what it exports to,
with its status, e.g., edited since it was last exported,
on the hub and in VS Code, as Overleaf sync's is.

There are two ways to use one, and importing it is optional:

- **By URL, inline in a document**,
  e.g., `<!-- calkit google-drawings https://... -->` in Markdown,
  or the same option on a figure in LaTeX, Quarto, or MyST.
  This needs no setup.
  The generated export stage records the URL,
  so the exported image still leads back to it,
  and when it was last edited is kept out of sight under
  `.calkit/google/`.
- **Imported to a path**,
  e.g., `calkit import google <url> figures/setup.gdraw`,
  which writes a small pointer file with the URL and when the file was
  last edited, using the extensions Google Drive for desktop uses.
  The pointer is shown with the project's files,
  and an edit in Google changes it,
  so Git lists it as modified, and committing it records which version
  the project used.
  A document names the pointer instead of the URL,
  e.g., `<!-- calkit google-drawings setup.gdraw -->`.

Either way, an export stage depends on when its source was last edited,
so editing it in Google puts the export out of date,
and the round trip is: open the source from the image,
edit it, come back, and the export reruns.

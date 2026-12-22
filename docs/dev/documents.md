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

A path Calkit reads is relative to the project root,
and a path the document's own tool reads follows that tool,
which is usually relative to the document.
Calkit's directives and macros work at the project's scope,
e.g., a stage they make runs in the project root,
so their paths name project files wherever the document is:

- `\ckfigure{figures/setup.pdf}` and `\ckvalue` paths in LaTeX.
  A LaTeX document is a bit of a subproject, e.g., `paper/`,
  with its figures made elsewhere, e.g., in `figures/`,
  and its folder is often synced as a whole, e.g., to Overleaf,
  or edited on its own.
  So Calkit copies each figure into the document's folder,
  which replaces a `map-paths` stage.
- A Markdown directive's source, e.g., the pointer in
  `<!-- calkit google-slides-export presentations/main.gslides -->`.
  The image on the line after it is Markdown's own,
  so it's relative to the document, as Markdown renderers expect.
- Figure options in Quarto and MyST, e.g., the source of a `ckfigure`.

## Directives and options

A Markdown directive is a Calkit command placed in the document:
it declares the stage it makes,
so it's named for that stage's kind,
e.g., `<!-- calkit google-slides-export ... -->`
says the image after it is a Google Slides export.
An option on a figure in LaTeX, Quarto, or MyST describes that figure,
so it names where the figure comes from,
e.g., `\ckfigure[google-slides=<url>]{figures/setup.png}`
says the figure has a Google Slides source.
The stage it makes is still a `google-slides-export`,
since stage kinds are actions.
Either way, the image's extension says the format.

Converting one image format to another, e.g., an SVG to a PDF with
Inkscape, isn't a directive:
it's a stage, e.g., `inkscape-export`, in the pipeline,
since it's part of making figures rather than of showing them.

Options use the casing typical of their language:
snake_case in Markdown directives, as in Calkit's YAML,
and kebab-case in LaTeX keyval options, Quarto attributes, and MyST
directive options.
An option naming something in another app uses that app's name for it.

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
  e.g., `<!-- calkit google-drawings-export https://... -->` in Markdown,
  or `google-drawings=https://...` on a figure in LaTeX, Quarto, or MyST.
  This needs no setup.
  The generated export stage records the URL,
  so the exported image still leads back to it,
  and when it was last edited is kept out of sight under
  `.calkit/google/`.
- **Imported to a path**,
  e.g., `calkit import google-drawings <url> figures/setup.gdraw`,
  which writes a small pointer file with the URL and when the file was
  last edited, using the extensions Google Drive for desktop uses.
  The pointer is shown with the project's files,
  and an edit in Google changes it,
  so Git lists it as modified, and committing it records which version
  the project used.
  A document names the pointer instead of the URL,
  e.g., `<!-- calkit google-drawings-export figures/setup.gdraw -->`,
  or, for a slide, with its ID, e.g.,
  `<!-- calkit google-slides-export presentations/main.gslides slide=g2c3_0_12 -->`.

Either way, an export stage depends on when its source was last edited,
so editing it in Google puts the export out of date,
and the round trip is: open the source from the image,
edit it, come back, and the export reruns.

## Project figures in other people's Google Docs

The other direction: a figure made in the project shown in a Google Doc
that isn't the project's,
e.g., a coauthor's draft or a lab's report,
kept up to date as the figure changes.
This is the planned design; the Google behavior it relies on hasn't been
tried yet.

- **A link carries the figure.**
  Copying a figure on the hub, from its context menu or by dragging it,
  copies its URL on the hub,
  e.g., `https://calkit.io/<owner>/<project>/figures/rates.png`.
  Pasted or dropped into a Google Doc, it becomes a link at the cursor.
  A copied image wouldn't work: Docs re-hosts a pasted image,
  likely dropping any metadata,
  and the Docs API can't set an image's alt text,
  which is how presentations find their figures.
- **The link becomes the figure.**
  The hub replaces the link with the image through the Docs API,
  at the link's position,
  when the browser extension sees the paste,
  or on the next sync of a doc linked to the project.
  Without either, the reader sees a link to the figure on the hub,
  so nothing is lost.
- **The doc records what it shows.**
  The image gets a Docs named range, e.g.,
  `calkit:<owner>/<project>/figures/rates.png@<content hash>`,
  which moves with edits and can be set through the API,
  so the doc, not the hub, says which figure and which version it shows.
  The hub keeps an index of which docs show which projects' figures,
  recorded as each is inserted, since it can't search docs.
- **Sync status shows in the doc.**
  On a doc with figures from projects,
  the browser extension asks the hub which are out of date,
  and shows them in a small bar with an update button,
  which replaces each image keeping its size and place.
  Docs draws its pages on a canvas,
  so marking the images themselves would be fragile.
  A doc someone else owns is only updated when asked;
  one the project exports itself, with a `google-docs-export` stage,
  gets its figures as the stage's inputs, as a presentation does.
- **The extension comes first, then maybe an add-on.**
  The extension is already signed in to the hub and has a figure picker.
  A Google Workspace add-on would reach collaborators without the
  extension, and could show the links as smart chips,
  but needs Google's review and its own sign-in to the hub.
  Since the doc and the hub's index hold the links,
  an add-on would be another client with nothing to migrate.

To check before building:
Docs turns a pasted URL into a link,
a link dragged in from another tab lands where it's dropped,
a named range over an inline image stays on it through edits,
`replaceImage` keeps an image's size and place in Docs as in Slides,
and the Docs API can't set alt text,
since if it can, alt text works as it does in Slides.

## Composites and their components

<!-- TODO: needs human review -->

A composite is a file that shows figures, values, or tables from the
project, i.e., its components,
e.g., a PowerPoint deck,
or a LaTeX, Quarto, or MyST document.
Composites can nest:
a composite figure is a deck that shows the project's plots and values,
exported to an image a paper then shows.
`calkit/composites.py` reads each format's components,
so one set of commands covers them all,
`calkit list components`, `calkit list composites`,
and `calkit describe composite`.

- **What counts as a composite.**
  A deck is one when it's kept in Git or DVC,
  or listed in `calkit.yaml`,
  and has at least one link,
  since people present straight from decks no stage exports;
  the graph finds decks the same way.
  A document is one when a LaTeX, Quarto, or MyST stage builds it.
  A subproject's composites are its own.
- **Only what Calkit put there.**
  A document's components are what Calkit's commands show,
  e.g., calkit.sty's `\ckfigure` and `\ckvalue`,
  not a plain `\includegraphics` or `\input`,
  whose files may not come from the project's pipeline.
  Google files aren't read yet.
- **Nested composites are expanded.**
  Describing a composite follows each component to the stage that makes
  it, and when that stage exports another composite,
  describes that one beneath it,
  so a stale plot in a composite figure shows up in the talk that shows
  the figure.
  A composite already being described isn't followed again,
  so a loop can't recurse forever.
- **One way to write a component.**
  Listings write a value as its file and key, e.g.,
  `results/summary.json › cp_max (.2f)`,
  as the add-in does,
  rather than as any one format's syntax.

## Presentations: PowerPoint, and later Google Slides

<!-- TODO: needs human review -->

A presentation is edited by people in its own app,
so Calkit doesn't build it the way it builds a LaTeX document.
Its shapes are linked to the project's files instead,
and the latest of each is put in place,
keeping what the person made of the slide:
its position, width, and style.

### Same components, typed, in every format

<!-- TODO: needs human review -->

Text formats embed components as typed commands,
e.g., `\ckfigure`, `\cktable`, and `\ckvalue` in LaTeX,
or `{{< ckvalue >}}` in Quarto.
A presentation's link names the kind the same way,
e.g., `kind=figure`, rather than leaving it to follow from the shape or
the file,
so a figure is a figure in every format,
and tools that work across them,
e.g., the connections graph, the hub's index,
or an agent moving a paper's figures into a talk,
see one set of components.
The shape still has to suit the kind,
e.g., a picture can't show a value,
but that's a check between two named things, not a guess,
and leaves room for pairs that make sense later,
e.g., a table drawn as a picture.
Kinds were first inferred,
a key meaning a value, a CSV a table, and anything else a figure,
which broke down as soon as a CSV could be a chart
or a JSON file a table.

### One reference model, written as a URI

<!-- TODO: needs human review -->

Every reference to a component has four parts,
whichever format it's in:
the project it's in;
a source in it, i.e., a path, or a name, never both;
what to read from it, e.g., a key;
and how to show it, e.g., a format.
Each format parses into that model,
and `calkit/presentations.py` resolves it,
for PowerPoint and Google Slides alike.

In a presentation it's written as a URI,
with the project's hub, owner, and name before the path,
and each setting named as the text commands name it:

- `calkit://calkit.io/alice/wake/figures/rates.png?kind=figure`
  on a picture,
- `calkit://calkit.io/alice/wake/results/cases.csv?kind=table`
  on a table,
- `calkit://calkit.io/alice/wake/results/wake.json?kind=value&key=deficit`
  on text,
- `calkit://calkit.io/alice/wake?kind=result&name=wake`
  on a table, for a named result, with no path.

The first form was `calkit:path#key:fmt`,
and `calkit figure path key=...` was considered,
but a URI won because:

- **It takes new settings without new syntax**,
  e.g., a table's rows, a PDF's page, a spreadsheet's sheet,
  or a version with `rev=`.
- **It has standard escaping**,
  so a `:` in a key, a `+` or `%` in a format,
  a space in a path,
  or a template like `{value:.1f} m/s` round-trips,
  where the first form broke on them,
  and a space-separated form would need its own quoting.
- **It fits every slot these apps have**,
  i.e., an alt text title, a field's type, a shape tag,
  a Word content control's tag, or a hyperlink.
  JSON would carry as much, but only fits hidden storage.
- **It matches the hub's URL for the file**,
  e.g., `https://calkit.io/alice/wake/figures/rates.png`,
  apart from the scheme and settings.

It's encoded as Python's `urlencode` encodes a query,
which the add-in's `URLSearchParams` decodes, and the reverse,
with the settings in a fixed order,
so the same component is always written the same way.
Settings a version doesn't know are kept when it rewrites a link,
so an older add-in doesn't drop a newer Calkit's setting.
A link without a kind is an error,
and so is a `#`, so a link in the first form is never misread,
and a link naming both a path and a result.
Anyone who can edit a deck can link a shape to any path,
so a path leaving the project is refused.
This is a different scheme from the `ck://` DVC remote,
which names where a project's data is kept, not a component.

### Links name their project

<!-- TODO: needs human review -->

Text documents mostly live in their project's repo,
so a path relative to the project is enough.
Presentations and other WYSIWYG documents get emailed, put in shared
drives, and copied between people,
and slides get copied from one deck into another,
so a link has to say which project it means,
or it silently shows another project's file of the same name.
So a link names the project's hub, owner, and name whenever they're known,
i.e., when `calkit.yaml` has an owner and name,
with the hub it names, or `calkit.io`.
A project without them, e.g., one kept offline,
with no hub or even a Git host,
writes `calkit:figures/rates.png?kind=figure`,
relative to the project holding the deck.

A link to the project holding the deck is read from its working tree,
e.g., on a clone, in CI, or offline.
The deck records the project it was last updated in,
in PowerPoint as the custom document property `calkit-project`,
e.g., `calkit://calkit.io/calkit/example-powerpoint`,
and later, in Google Slides, as the Drive file's app properties.
Links to that project are read as the deck's own too,
so a deck in a fork, a renamed project,
or a project started from a template still shows its own files,
and updating it rewrites them,
along with any relative ones, to name the project as it is now.

Links to other projects are refused until they're built.
In a project, they'd be read through an `imported_from` entry pinning the
other project at a commit, made when the component is inserted,
so the pin shows in `calkit.yaml` rather than inside the deck,
and staleness shows across projects as it does for any import.
A deck in no project would read the latest from a local clone,
found with the folders recorded in `~/.calkit/project-paths.json`,
or from the hub.

### Where a PowerPoint link is kept

A shape's link is its alt text title,
where Google Slides keeps one too,
leaving the description for the alt text people read.
PowerPoint on a Mac shows the title where there's no description,
and LibreOffice drops picture and table titles when it saves,
so linked decks are edited in PowerPoint.

### Values inside sentences

A value in a sentence is a field, `a:fld` with the link as its type,
which PowerPoint keeps, shows the text of, and lets people edit around,
like a slide number.
Someone typing one writes the link in double braces,
which the next update turns into a field in the style it was typed in.
LibreOffice drops fields of types it doesn't know,
so decks with them are edited in PowerPoint.

### Updating doesn't happen behind the person's back

The deck is a source, often open in PowerPoint while the pipeline runs,
and saving it there would undo an update made underneath.
So `calkit run` never writes to it:
a `pptx-export` stage fills a copy before exporting,
so its PDF is always current,
and depends on the linked files, read from the deck and cached by its
size and time, as a LaTeX stage reads its document.
Updating the deck itself is asked for:
`calkit office update-pptx`, with the deck closed,
or the add-in's update, with it open.
Updating a figure keeps its position and width,
a value keeps its first run's style,
and a table keeps its width and copies its last row's or column's
styling when it grows.

### In the project graph

`calkit.connections` shows what a deck is linked to the way it shows
what a LaTeX document shows: each link is an input with its kind and
key, wired to what makes it, or missing if it has no origin,
e.g., a file that doesn't exist.
People present straight from a deck no stage exports,
so one listed in `presentations`,
or kept in Git or DVC with at least one link,
is a component of its own, `deck:<path>`, with no stage,
read through the same cache as the pipeline.
It has no staleness, since nothing records when it was last filled;
telling would mean filling a copy, as `update-pptx` does,
which is too slow for the graph.

### Expanding to Google Slides

A `google-slides-export` stage already fills a presentation's linked
images, text boxes, and tables through the hub before exporting it,
reading the same links from alt text titles.
What's missing is inserting and updating while editing,
which would be another implementation of the PowerPoint add-in's host
interface,
with the hub as the proxy to the Slides API,
from a Google Workspace add-on or the browser extension.
Slides has no fields,
so a value in a sentence needs another way to carry its link,
which is still open.

Not yet built:
telling which shapes in a deck are out of date without updating it,
which needs the version each shows recorded on the shape,
and SVG figures, which need a PNG beside them for PowerPoint.

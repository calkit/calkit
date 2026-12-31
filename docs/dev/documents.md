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
A kind is what the project declares the thing as.
A value is the least specific,
and doesn't say whether it's an input or an output;
a result is an output, and a parameter an input that changes what the
pipeline does,
though parameters have no links yet.
A result can be one value or a set,
so it suits either text or a table,
and its contents decide which.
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
  on a table, for a named result, with no path,
- `calkit://calkit.io/alice/wake?kind=result&name=wake&key=deficit`
  on text, for one value in it.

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
A link with a `rev` is locked to that version of its project,
e.g., last week's slide in an append-only deck,
so updating skips it and nothing depends on its file.
It's understood before anything writes one,
since a version ignoring it would update a figure someone had locked.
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
A project is taken for the one a link names if it has that name,
is in the same repo, or has a commit the shape is from,
since paths like `figures/plot.png` are common to many projects.

A deck can show things from several projects, each updated from its own:
the project the deck is in or updated from, if that's the one,
or else a checkout on this machine,
or else its hub, but only if that's the one in use,
since anyone can make a deck that names any hub.
One that can't be reached is left as it is and named,
without stopping the rest.
An export fills in only what's from the stage's own project,
and leaves the rest as the deck shows it,
so a `calkit run` never depends on another project being at hand;
the deck itself, committed, is the pinned copy.

### Where a PowerPoint link is kept

A shape's link is kept in a hidden shape tag, `CALKIT_COMPONENT`,
which PowerPoint keeps, Office.js and python-pptx can both read and write,
and no pane shows.
It was first kept in the alt text, but that's the wrong slot for
something only tools read:
the description is read aloud by screen readers,
and the title, which Google Slides uses,
is what PowerPoint on a Mac shows in its one Alt Text box
where there's no description,
inviting people to type over it.
The cost is that a shape's link can't be seen from its alt text,
only in the add-in, which shows where each shape comes from,
or with `calkit list components`.

A link in an alt text title is still read,
e.g., from a deck built by an agent with python-pptx,
or exported from Google Slides, which has no hidden per-shape storage,
and Calkit moves it into the tag whenever it saves the deck,
clearing the title.
A title link wins over the tag,
since it can only have been written since that save.

<!-- TODO: needs human review -->

LibreOffice drops shape tags and links in fields when it saves,
so linked decks are edited in PowerPoint.
It keeps the deck's `calkit-project` property,
so a deck that names a project with nothing in it linked is warned about.
`calkit office connect-pptx` can link it again from what it shows,
but only what hasn't changed in the project since.
No alt text field would do better on every kind of shape:
LibreOffice keeps the title only on text boxes,
and the description on all but tables.
It keeps the shape's name on all of them,
i.e., what PowerPoint's selection pane lists, e.g., "Picture 2",
so the link is backed up there, after a label people can read,
and read when a shape has no tag.
A question in `decisions/calkit.yaml` has the evidence.

The name isn't where the link is kept, though:
people see and edit it, and it can matter,
e.g., Morph pairs shapes whose names start with `!!`,
so only a name PowerPoint or Google Slides gave is replaced.
Nor can it hold the values in a text box's sentences.
The cost is that code finding a linked shape by its default name,
e.g., with python-pptx, no longer does.

### Values inside sentences

A value in a sentence is a field, `a:fld` with the link as its type,
which PowerPoint keeps, shows the text of, and lets people edit around,
like a slide number.
Someone typing one writes the link in double braces,
which the next update turns into a field in the style it was typed in.
LibreOffice drops fields of types it doesn't know,
so decks with them are edited in PowerPoint.

Office.js can neither make nor read fields,
so each shape with values in its sentences also lists them in a
`CALKIT_VALUES` tag,
as JSON entries with the link, the text shown,
and where it starts in the shape's text,
counting each paragraph and line break as one character.
Calkit writes an entry for every field whenever it saves the deck,
so the add-in sees values however they were linked,
and the add-in writes one when it puts a value in a sentence,
with its text rather than a field,
which Calkit turns into a field on its next update.
Entries are paired with fields by link and nearest start,
not by text, so an entry still matches its field after an update changes
the number.
An entry whose text can't be found, e.g., edited away,
is kept and reported rather than dropped.

### Each shape records its version

<!-- TODO: needs human review -->

What each file was when a shape showed it is recorded on the shape,
in a hidden `CALKIT_SOURCES` tag, a JSON object keyed by link, with:

- `sha256`, the file's hash,
  which is what says whether there's a newer version.
  It isn't DVC's MD5, since the add-in's WebCrypto has no MD5.
- `commit`, and `dirty`, whether the file differed from it,
  by Git, or for a file DVC tracks,
  by the hash in that commit's `dvc.lock` or `.dvc` file.
- `git_repo_url` and `project_path`, the project's folder in the repo,
  so it's found without a hub.

It's on the shape, not the deck,
since slides get copied between decks,
and one deck can show several projects at different versions.
It's rewritten only when the content changes,
or a commit first has that content,
so an unrelated commit doesn't change the deck.

A newer version and an out-of-date file are different things:
the first is fixed by updating the deck,
and the second by running the project's pipeline,
so they're shown apart.
DVC calls a stage out of date only when its own inputs changed,
so provenance's `stale_stages` lists every stage from the first
out-of-date one to the file, which is what has to run.

### Updating doesn't happen behind the person's back

The deck is a source, often open in PowerPoint while the pipeline runs,
and saving it there would undo an update made underneath.
So `calkit run` never writes to it:
a `pptx-export` stage fills a copy before exporting,
so its PDF is always current,
and depends on the linked files, read from the deck and cached by its
size and time, as a LaTeX stage reads its document.
Nor does updating a deck run a pipeline without asking.
Updating the deck itself is asked for:
`calkit office update-pptx`, with the deck closed,
or the add-in's update, with it open.
The two agree because the add-in's core ports Calkit's link parsing
and value formatting,
checked against cases written by Python's own `format()`.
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
It has no staleness in the graph,
since telling means reading every file it shows,
which `calkit office check-pptx` does.

### Components and links

What a composite, e.g., a deck, shows from the project is a component:
a figure, value, or table.
"Link" is kept for the connection the local server makes between the
add-in and Calkit on this machine, `calkit office link`,
so the add-in's search for what a deck already shows is
**Find components**, and the tag is `CALKIT_COMPONENT`, not
`CALKIT_LINK`.
The `calkit:` URI a component is recorded with is still called its link
in the code, e.g., `calkit.pptx_links`,
but the command that records them on what a deck already shows is
`calkit office connect-pptx`, since it has nothing to do with that server.

### Inserting and updating while editing

The PowerPoint add-in lets someone insert a project's figures, values,
and tables while editing, and update them in place,
since asking people to type links,
or to drag files in and link them,
isn't easier than replacing figures by hand.
It's a web page in PowerPoint's task pane, using Office.js.

- **One core, one small host interface.**
  `office-addin/src/core/` holds what doesn't depend on PowerPoint,
  i.e., links, value formats, CSV tables, PDF rendering with pdf.js,
  and the hub and local clients,
  and imports nothing from Office.js,
  so a Google Slides host can reuse it.
  `src/powerpoint/` implements the host:
  find linked shapes, insert each kind, and update one.
- **Where the project comes from.**
  A deck saved in a project's folder belongs to that project,
  with nothing to choose and no sign-in.
  Otherwise it's the deck's `calkit-project` property,
  and otherwise the person picks one,
  which is then recorded there,
  so a copy that's emailed still says where it came from.
  Files are read from the checkout on this machine when there is one,
  so what isn't pushed yet shows,
  and otherwise from the hub, signing in with the device flow.
- **Inserting.**
  Insert puts a component on the current slide,
  or in an empty placeholder that's selected, already linked.
  **In text** puts a value in a sentence and shows it right away,
  recorded in `CALKIT_VALUES` as above.
- **Updating.**
  Update all refreshes every linked shape from its own project,
  keeping each figure's position and width.
  It first asks each project whether what's shown is out of date there,
  and offers to run only the stages behind it,
  one project at a time, so one failing leaves only its shapes as they are.
  Projects not on this machine are checked on the hub, but not run.
  A figure's content hash is kept in a `CALKIT_FIGURE_SHA256` tag,
  so unchanged figures are skipped.
- **Finding components.**
  A deck often already shows the project's results, pasted or typed,
  so Find components sends the deck as it's open, unsaved changes
  included, to the local link,
  which matches its pictures and numbers against the project's files,
  as `calkit office connect-pptx` does,
  and each match is linked only once confirmed.
- **Working on the project from the deck.**
  Editing a figure means leaving the deck for its source,
  e.g., a notebook, or another deck it's exported from,
  and coming back to it updated, as with Overleaf.
  Selecting a linked shape shows its version, whether there's a newer
  one, the stage that makes it, and whether that's out of date,
  with Edit source, Run & update, and Update;
  a Project tab shows stale stages and unsaved files,
  with Save, which commits and pushes,
  and Add to pipeline, which adds a `pptx-export` stage for the deck.
  Office.js can't save the deck, so Save asks for it to be saved first.

### Reaching the project on this machine

The add-in's page runs in a browser sandbox,
so it can't read files or run programs,
and Office add-ins can't use the native messaging the browser extension
uses.
So the link serves the browser extension's request handlers,
plus the add-in's, over HTTPS on `localhost:43117`:

- **HTTPS with a local certificate.**
  A page served over HTTPS can't reach plain HTTP,
  so the link makes its own certificate authority and a localhost
  certificate, which `calkit office link install` trusts.
  The certificate is reissued before it expires,
  and is valid for at most 397 days, the longest Apple accepts.
  Until it has its own, it uses the one the add-in's dev setup trusts,
  if there is one.
- **Only the add-in's origins.**
  It listens on loopback only,
  and answers only pages from Calkit's hubs, the dev server,
  and any in `CALKIT_OFFICE_ORIGINS`, by the `Origin` header,
  which a page can't forge.
  Anything else gets a 403 without CORS headers,
  so other sites can't drive this machine through it.
  A refused request's body is read first, if it's small,
  so the refusal isn't lost to a connection reset.
- **Started at login.**
  `calkit office link install` trusts the certificate, sideloads the manifest,
  and starts the link at each login,
  with a launchd agent on macOS, which restarts it if it stops,
  or a Startup script on Windows.
  It runs as `python -m calkit.office_link`, skipping the CLI,
  and keeps its certificates and an error log in `~/.calkit/office-link`.
  `calkit office link uninstall` undoes it all.
- **Optional.**
  Without it, the add-in works from the hub alone,
  which is what Microsoft's review needs,
  since an add-in may not require software its listing doesn't name.

### Hosting and publishing

The hub serves the add-in at `/office/`, with its manifest at
`/office/manifest.xml`,
so the task pane shares the web app's origin,
which the API already allows,
and a fix reaches everyone with the next hub deploy,
with no review by Microsoft unless the manifest changes.
Each hub's manifest has its own ID,
a name-based UUID from the hub's URL,
so a self-hosted hub's add-in can be installed beside calkit.io's.
It's installed with `calkit office link install`,
deployed by an organization's Microsoft 365 admin from the manifest's URL,
or listed in Microsoft Marketplace;
`office-addin/README.md` has the steps.
It needs PowerPointApi 1.10,
i.e., Microsoft 365, PowerPoint 2024, or PowerPoint on the web.

### Expanding to Google Slides

A `google-slides-export` stage already fills a presentation's linked
images, text boxes, and tables through the hub before exporting it,
reading the same links from alt text titles,
since Slides has no hidden storage on a shape.
What's missing is inserting and updating while editing,
which would be another implementation of the add-in's host interface,
with the hub as the proxy to the Slides API,
from a Google Workspace add-on or the browser extension.
A Slides deck's project would be kept in its Drive file's app properties.
Slides has no fields,
so a value in a sentence needs another way to carry its link,
which is still open.

Not yet built:
serving the add-in from the hub,
which changes how the frontend image is built;
running another machine's projects, e.g., on GitHub Actions,
to bring a deck up to date;
locking a shape to a version from the add-in;
and SVG figures, which need a PNG beside them for PowerPoint.

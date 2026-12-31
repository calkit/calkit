<!-- TODO: needs human review -->

# Google Workspace integration

Google Slides, Drawings, Docs, and Sheets are convenient places to make a
poster, a diagram, or a document with collaborators, since they work in the
browser with nothing to install.
The catch is the same as with any file made outside the project:
figures have to be copied in by hand each time they change,
and exports, e.g., a PDF or a PNG, easily fall out of step with the file
they came from.

With Calkit, a Google Workspace file is part of the project.
The pipeline exports it, e.g., a drawing to a PNG or a sheet to a CSV,
and the export goes out of date when the file is edited in Google,
just as it would when a script changes.
A Google Slides presentation can also show the project's latest figures,
values, and tables, and its slides can be exported as figures.

## Connecting your Google account

Calkit reaches Google through your Calkit account,
so connect Google there once:
in your [Calkit account settings](https://calkit.io/settings?tab=connected-accounts),
under **Connected accounts**, click **Connect** next to Google.

If you run a command that needs Google before connecting it,
Calkit opens that page for you and carries on once it's connected.

Calkit can only see the files it creates,
or ones you select for it in Google's file picker,
not the rest of your Google Drive.

Google asks which of your accounts to connect.
A work or school account's administrator may not allow apps like Calkit,
in which case Google says so; connect a personal account instead.
Only one Google account can be connected at a time.

## Creating a presentation

On the hub, open the project's **Presentations** page,
click **+**, and choose **New Google Slides presentation**.
Give it a title, whether it's slides or a poster,
and where the exported PDF should go in the project.
Calkit creates the presentation in your Google Drive,
adds it to the project,
and gives you a link to open it in Google Slides.

From the command line, the same thing is:

```sh
calkit new google-slides --title "My poster" --kind poster \
    --path poster/poster.pdf --figure figures/rates.png
```

To add a presentation you already have, use its URL:

```sh
calkit import google-slides https://docs.google.com/presentation/d/... \
    -o talk/talk.pdf -o talk/talk.pptx
```

## Adding a drawing, document, or spreadsheet

Any Google Slides, Drawings, Docs, or Sheets file can be exported to the
project by its URL, to one or more files whose extensions say the format:

```sh
calkit import google-drawings https://docs.google.com/drawings/d/... \
    -o figures/overview.png -o figures/overview.pdf
```

- A drawing can be exported to PNG, JPEG, SVG, or PDF,
  and is added to the project's figures.
- A document can be exported to PDF, Word (`.docx`), Markdown, or text.
  Its comments are kept in Markdown, as
  `<!-- COMMENT ... -->` blocks above what they're about,
  unless `--no-comments` is used.
  Anyone who can see the project can see them.
- A spreadsheet can be exported to Excel (`.xlsx`), PDF, CSV, or TSV.
  A CSV or TSV holds the first sheet.
- A presentation can be exported to PDF or PowerPoint (`.pptx`),
  and its PDFs are added to the project's presentations.

<!-- TODO: needs human review -->

The file is exported right away, unless `--no-run` is used.

If Calkit can't open the file yet, e.g., because you made it in Google
Drive, Calkit opens Google's file picker with it selected,
so you can let Calkit open it, and carries on once you have.
You can also select files there yourself, from
**Connected accounts** in your
[Calkit account settings](https://calkit.io/settings?tab=connected-accounts).

### Showing one in a Markdown file

An image in a Markdown file can come straight from a Google file,
with no stage to write, by naming the file's URL in a comment above it:

```markdown
<!-- calkit google-drawings-export https://docs.google.com/drawings/d/.../edit -->

![Setup](img/setup.png)
```

The file needs a `markdown` stage, which Calkit uses to add the export.
See [Runnable Markdown](pipeline/markdown.md#images-from-google-workspace).

<!-- TODO: needs human review -->

### Showing one in LaTeX, Quarto, or MyST

A figure in LaTeX, Quarto, or MyST can say which Google file it's
exported from, with an option naming the file's app:
`google-slides`, `google-drawings`, `google-docs`, or `google-sheets`.
In LaTeX:

```latex
\ckfigure[width=0.5\linewidth,google-drawings={https://docs.google.com/drawings/d/.../edit}]{figures/setup.png}
```

In Quarto:

```markdown
::: {.ckfigure src="figures/setup.png" google-drawings="https://docs.google.com/drawings/d/.../edit"}
Setup
:::
```

In MyST:

````markdown
```{ckfigure} figures/setup.png
:google-drawings: https://docs.google.com/drawings/d/.../edit

Setup
```
````

Calkit adds a stage that exports the file to the figure,
named for the document's stage and the figure, e.g., `paper/setup`,
which goes out of date when the file is edited in Google,
so the document is built after it.
The figure's path is relative to the project, as for any `ckfigure`,
and its extension says the format.
Figures from the same Google file are exported by one stage,
named for the first; give it `stage-name` to call it something else,
e.g., if two files' figures have the same name.
A figure several documents show is exported once,
by a stage named for the first of them,
which is frozen only if they all are.
In Quarto, a figure in a file the document includes isn't found;
put it in the document itself.

For one slide of a presentation, use its URL open at that slide,
or give the slide's ID with `slide`, e.g.,
`google-slides=https://docs.google.com/presentation/d/.../edit,slide=g2c3a1b9_0_12`.
In LaTeX, write a `#` in a URL as `\#` and a `%` as `\%`.
A bare `#` only works outside another command's argument,
so not, e.g., in `\fbox` or a Beamer frame.
These options are `\ckfigure`'s alone; `\includegraphics` doesn't take them.

## What's added to the project

The file itself stays in Google Drive.
The project gets a pipeline stage that exports it,
and for a presentation, the presentation,
in `calkit.yaml`:

```yaml
presentations:
  - path: poster/poster.pdf
    title: My poster
    kind: poster
pipeline:
  stages:
    export-poster:
      kind: google-slides-export
      url: https://docs.google.com/presentation/d/.../edit
      inputs:
        - figures/rates.png
      outputs:
        - poster/poster.pdf
        - poster/poster.pptx
```

- `poster/poster.pdf` is the exported presentation.
- `poster/poster.pptx` is a PowerPoint copy, so the project keeps an editable
  version even without Google.
  Leave it out with `--no-pptx`.
- `.calkit/google/` records when each file was last edited,
  which is how Calkit knows an export is out of date.
  It's committed with the project.

## Putting project figures in a presentation

Each PNG, JPEG, or GIF figure in the stage's `inputs` is put into the
presentation before it's exported.
Add one with `--figure` when creating or importing the presentation,
or by adding it to `inputs` in `calkit.yaml`.

The first time, a figure is added to the first slide,
so move and resize it where it belongs.
After that, each run replaces it in place with the latest version,
keeping its position and size.
Calkit finds it by its alt text title, a link to the figure,
e.g., `calkit://calkit.io/alice/wake/figures/rates.png?kind=figure`,
or `calkit:figures/rates.png?kind=figure` for short,
so a figure can be shown in more than one place by copying it.
If no image has that title, e.g., because it was deleted,
the next run adds the figure to the first slide again.

## Showing results and tables

A text box or a table in a presentation can show a value or a table from
the project, filled in each time the pipeline runs,
like `\ckvalue` and `\cktable` in LaTeX.

- For a value, add a text box, then set its alt text title
  (right-click, **Alt text**, **Advanced options**, **Title**)
  to `calkit:`, the results file, and its settings, as in
  [PowerPoint](powerpoint.md#including-project-components), e.g.,
  `calkit:results/wake.json?kind=value&key=mean_deficit&format=.2f`.
  Results files can be JSON, YAML, or TOML,
  and keys reach into nested values with dots, e.g., `case.score`.
  Formats are Python format specs, e.g., `.2f` for two decimal places,
  `.2r` for [two significant figures in full](latex.md#formatting-values),
  `.2m` for [scientific notation](latex.md#formatting-values),
  e.g., 1.23 × 10⁻⁴, or a template, e.g., `{value:.1f} m/s`.
- For a table, add a table, then set its alt text title to `calkit:`, a
  CSV or TSV file, and its kind, e.g.,
  `calkit:results/cases.csv?kind=table`.
  Its cells are filled with the file's, header first,
  and rows and columns are added or removed to fit.

Each run replaces the text and keeps its style,
e.g., a value's font and size, or a table's colors,
and leaves alone what's already up to date.
Add the files to the stage's `inputs`,
so the presentation goes out of date when they change:

```yaml
pipeline:
  stages:
    export-poster:
      kind: google-slides-export
      url: https://docs.google.com/presentation/d/.../edit
      inputs:
        - results/wake.json
        - results/cases.csv
      outputs:
        - poster/poster.pdf
```

On the hub, a presentation lists the figures, values, and tables it shows.

<!-- TODO: needs human review -->

## Editing a document in the project too

A Google Docs document can be kept the same as a Markdown file in the
project, so collaborators can write in Google Docs
while you, or an agent, edit the file:

```sh
calkit new google-docs-sync https://docs.google.com/document/d/... \
    docs/methods.md
```

This writes the file from the document and adds it to `calkit.yaml`:

```yaml
syncs:
  - kind: google-docs
    path: docs/methods.md
    url: https://docs.google.com/document/d/.../edit
```

Edit it in either place, then run:

```sh
calkit sync
```

which brings in what was edited in Google Docs, sends what was edited in the
file, and commits and pushes the file.
See [`calkit sync`](version-control.md#sync) for what else it syncs.
`calkit status` says which side has edits,
asking Google at most every five minutes.
To ask right away, run `calkit status -c syncs`.
The file is also listed with the project's documents on the Hub,
with buttons to open it in Google Docs and to sync it.

- Only the words that changed are edited in the document,
  so its formatting stays as it is.
  They're edited directly, not suggested.
- How the file is written doesn't matter,
  e.g., a formatter can wrap its lines or change its list markers.
- If both sides changed the same words, nothing is sent,
  and the file gets both versions between `<<<<<<<` and `>>>>>>>` marks.
  Keep what should stay, delete the marks, and sync again.
- The document's comments are kept in the file,
  as `<!-- COMMENT ... -->` blocks above what they're about,
  unless `--no-comments` is used.
  Comments and replies written in the file aren't sent to Google Docs yet.
  A comment whose text is gone from the document, whichever side removed it,
  goes to the top of the file, with any replies,
  until it's resolved in Google Docs.
  Its `highlight` says what it was on, with `detached: true`.
- If a sync would change text in the document that wasn't changed in the
  file, it stops with an error instead.
- [Values](pipeline/markdown.md#values) the pipeline fills in are sent as
  text.
  If someone edits only the value in Google Docs, it's put back,
  since the next run would do so anyway.
  If they rewrote the sentence it's in, that's a conflict to resolve.
  A document showing out-of-date values or figures isn't sent;
  run `calkit run` first.

### Images and figures

Images are synced too, including figures the pipeline makes:

```markdown
![Power at each wind speed.](../figures/power.png)
```

- After `calkit run` changes a figure, `calkit sync` replaces it in the
  document, where it is and as wide as it is there.
- An image added in Google Docs is saved beside the Markdown file, e.g.,
  `docs/img/methods.md/1.png` for `docs/methods.md`,
  and one replaced there replaces its file here.
  Google exports these only as large as they're shown,
  so put the original in the project instead if you need its full resolution.
  Large ones go in DVC.
- Resizing an image in Google Docs doesn't change its file.
- A figure the pipeline makes, or one that's imported,
  is put back if it's replaced in Google Docs.
- If one was changed on both sides, nothing is sent,
  and the file gets both for you to choose from, like any other conflict.

Google Docs takes PNG, JPEG, and GIF images, up to 25 megapixels,
so save a copy of a PDF or SVG figure as one of those.
To say how wide a new one should be, use HTML,
e.g., `<img src="../figures/power.png" width="400">`.
Alt text and captions in the brackets stay in the file.

Google can only copy an image from a URL,
so the hub gives it one that can't be guessed
and stops working once the image is copied.

### Freezing a document

<!-- TODO: needs human review -->

After sending a document to someone,
freeze its values and figures so later results don't replace them:

```sh
calkit freeze docs/methods.md
```

The document isn't changed by this,
as long as it shows what the project has at that commit;
if it was last synced at an earlier one, give that with `--ref`.
Edits to the text, and comments, still sync both ways.
See [freezing what a document shows](pipeline/markdown.md#freezing-what-a-document-shows).

### What can't be sent yet

Text, headings, lists, links, images, and table rows can be edited from the
file.
New tables, table columns, code blocks, footnotes, checklists, and other HTML
can't be sent yet, nor can edits to text with suggestions waiting,
rows with cells merged across them, or a document with several tabs.
If the file has any of those, the sync says where and changes nothing.
Math is sent as it's written, e.g., `$x^2$`.

`calkit import google-docs` is different:
it adds a stage that exports the document,
which overwrites any edits made to the file in the project.
If one already exports the document to the file,
`calkit new google-docs-sync` takes its place.

## Making figures in Google Slides

A slide can also be a figure,
e.g., a diagram or a composite figure drawn in Google Slides,
exported to the project like any other, e.g., for a paper on Overleaf.
Open the slide in Google Slides, copy its URL,
which ends with `#slide=id.` and the slide's ID, and run:

```sh
calkit new figure figures/setup.pdf --title "Setup" \
    --google-slide "https://docs.google.com/presentation/d/.../edit#slide=id.g2c3a1b9_0_12"
```

The stage that exports the presentation, or a new one if there isn't one,
then exports the slide too:

```yaml
pipeline:
  stages:
    export-diagrams:
      kind: google-slides-export
      url: https://docs.google.com/presentation/d/.../edit
      outputs:
        - path: figures/setup.pdf
          slide: g2c3a1b9_0_12
```

- The figure is cropped to what's drawn on the slide, plus a small margin.
- It can be a PDF, or a PNG at 300 DPI.
- The slide's speaker notes say which figure it is, e.g.,
  `calkit:figures/setup.pdf`, so whoever edits the presentation can tell.
- Slides can be reordered, since they're found by ID.
  If the slide is deleted, the export says so,
  and names a slide whose notes still say which figure it is, e.g., a copy.
- A skipped slide can't be exported, since Google leaves it out of exports.

## Keeping the export up to date

Run the pipeline as usual:

```sh
calkit run
```

which checks Google for edits first,
then exports each file that changed,
putting figures, values, and tables into presentations first.

`calkit status` and `calkit pull` also check whether files were edited,
so they show as out of date.
`calkit status` checks each file at most every five minutes.
To only check Google, run:

```sh
calkit pull google
```

If you're offline, `calkit status` warns that it couldn't check,
and shows everything else as usual.

## Working with collaborators

A file belongs to whoever created it in Google Drive,
but everyone with access to the project can use it.

- Each collaborator is given edit access to the file in Google Drive,
  or view access if they can only read the project,
  when it's added to the project and when they join the project,
  so they can open it in Google.
  It's shared with the email of the Google account they signed in to
  Calkit with, or otherwise their Calkit email, once it's verified.
- Removing someone from the project, or deleting the project,
  takes that access back,
  unless another of their projects uses the file.
  Access they had before is left alone.
- Running the pipeline goes through the Google account of whoever added the
  file to the project, so collaborators can export it, and put figures in
  a presentation, without connecting their own Google account.
  If that person disconnects Google from Calkit,
  the project can't reach the file until they connect it again.
  If they leave the project,
  the access given through their account is taken back,
  and someone else can add the file again with theirs.

## Making a project public

Making a project public doesn't change who can see its files in Google;
anyone can see their exports in the project.
To also let anyone with a file's link view it,
check **Also let anyone with the link view its Google files**
when making the project public.
That includes a presentation's speaker notes and skipped slides,
which aren't in the exported PDF.
Making the project private again stops that,
unless anyone with the link could view it before.

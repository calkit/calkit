<!-- TODO: needs human review -->

# PowerPoint

A slide deck is often where results first reach other people,
e.g., a talk, a progress report for a sponsor, or a lab meeting,
and it's usually built by pasting in figures and typing in numbers,
which go stale as soon as the analysis changes.

With Calkit, a PowerPoint deck stays a file you edit in PowerPoint,
with its layout, text, and styling all yours,
and the shapes that show the project's results include them from the files
the pipeline makes:
pictures include figures, text includes values from results files,
and tables include CSV or TSV files.
Each is edited at its source, not in the deck,
and updating the deck puts the latest of each in place,
keeping its position, size, and style,
and the pipeline exports it to PDF with everything current.

## Including project components

<!-- TODO: needs human review -->

A shape includes a figure, table, value, or result by a Calkit link in a
hidden tag on it, `CALKIT_COMPONENT`,
which PowerPoint keeps but doesn't show,
so its alt text stays for people.
Links are written by tools, e.g., an AI agent or the Calkit add-in for
PowerPoint, not typed.
One in a shape's alt text title, as an agent or Google Slides writes it,
is read too, and moved into the tag when Calkit next saves the deck.
Each is a URI naming the project,
what it shows by its file's path from the project's root or by its name,
never both,
and the kind of thing it is, which has to suit the shape,
e.g., `calkit://calkit.io/alice/sales/figures/monthly-gain.png?kind=figure`.
Decks get sent, copied, and kept outside the project's folder,
so a link names the project's hub, owner, and name,
and still leads back to it from anywhere.
In a project without an owner and name, e.g., one kept offline,
links start with `calkit:` and the path instead,
e.g., `calkit:figures/monthly-gain.png?kind=figure`,
and are read from the project the deck is in.
The examples below are written that way for short:

- **A figure** is a picture linked to a PNG, JPEG, GIF, or PDF,
  e.g., `calkit:figures/monthly-gain.png?kind=figure`.
  It keeps the picture's place and width;
  its height follows the figure's shape.
  A PDF's first page is shown, at 300 DPI.
- **A value** is a text box, or a shape with text,
  linked to a JSON, YAML, or TOML results file with a key and, optionally,
  a format,
  e.g., `calkit:results/gain.json?kind=value&key=pct&format=.1f`,
  with the same settings as the `ckvalue` shortcode in
  [Quarto](quarto.md#values-from-the-pipeline).
  Keys reach into nested values with dots, e.g., `farm.pct`,
  and formats are Python format specs, e.g., `.2f` or `,.0f`,
  `.2r` for [two significant figures in full](latex.md#formatting-values),
  `.2m` for [scientific notation](latex.md#formatting-values),
  e.g., 1.23 × 10⁻⁴,
  or a template, e.g., `{value:.1f} m/s`.
  Its whole text becomes the value, in the style of its first character.
- **A value in a sentence** is a field PowerPoint shows as the value,
  with the link as its type,
  so it can be edited around like any other text.
  <!-- TODO: needs human review -->
- **Values**, e.g., a JSON, YAML, or TOML results file,
  are a table linked to the file,
  e.g., `calkit:results/gain.json?kind=values`,
  showing each key beside its value,
  with nested keys joined to their parent's with dots.
  A key picks values nested in the file, e.g., `key=farm`,
  but not a single value, which is linked as a value.
  A list shows its items separated by commas.
- **A result**, i.e., what `calkit.yaml` declares as one,
  is linked by its name, e.g., `calkit:?kind=result&name=gain`.
  It can be a set of values, shown in a table as above,
  or a single value, shown in text with an optional format.
  A key picks one from a set,
  e.g., `calkit:?kind=result&name=gain&key=pct&format=.1f`.

<!-- TODO: needs human review -->

Anything named in `calkit.yaml` is linked by its name,
as [documents](latex.md) refer to it:
a figure, table, or result its section or a stage's output names,
or a value an output names with its key,
e.g., `calkit:?kind=value&name=slope`, with no key.
The kind is what `calkit.yaml` declares it as,
so a named result isn't found as a value.

- **A table** is a table linked to a CSV or TSV file,
  e.g., `calkit:results/monthly.csv?kind=table`.
  Its cells are filled with the file's, header first,
  and rows and columns are added or removed to fit,
  each new one styled like the last.

Settings are encoded as in any URI, e.g., a format of `+.2f` is
`format=%2B.2f`, and ones Calkit doesn't know are kept.
Updating a deck rewrites its links to name its project as it is then.
A deck can show things from several projects,
e.g., on a slide copied from another project's deck,
and each is updated from its own.
The same links work in [Google Slides](google-workspace.md).

<!-- TODO: needs human review -->

To keep a slide as it was presented,
add `rev` to a link's settings with the commit or tag it shows,
e.g., `calkit:figures/plot.png?kind=figure&rev=v1.0`.
Updating leaves that shape alone and says so,
and it isn't an input of the stage exporting the deck.

## Updating a deck

Close the deck in PowerPoint, then run:

```sh
calkit office update-pptx slides/deck.pptx
```

which lists each linked shape it updated,
and leaves the file alone if everything is already up to date.
Each shape also records which version of its file it shows,
i.e., the commit and Git repo it's from,
so a deck, or one slide copied from it, can be traced from anywhere.
Files with uncommitted changes are listed,
since no commit has what the deck shows;
save the project and update again to record one that does.
Linked files that don't exist yet,
e.g., because the stage making them hasn't run,
are reported by name and slide.

<!-- TODO: needs human review -->

A deck kept outside its project, e.g., one that was emailed,
is updated the same way, from any folder.
Each shape is filled from its own project on your machine, if it's there,
or else with what was last pushed to its hub,
if that's the hub you use, logging in if the project isn't public.
Shapes from a project that neither has are left as they are, and listed;
clone the project and run it again.

A deck from another project isn't filled from the one you're in,
since their files can have the same paths.
To link a deck to the current project instead,
e.g., in a fork, after renaming the project,
or for a deck started from a template, use `--relink`.

## Checking a deck

<!-- TODO: needs human review -->

To see where everything in a deck is from without changing it, run:

```sh
calkit office check-pptx slides/deck.pptx
```

For each linked shape, it shows the project and version it's from and:

- **Newer version available**, if its file has changed since,
  so updating the deck would change it.
- **Out of date in its project**, with the stages to run,
  if the file itself is behind what it's made from,
  so its project's pipeline should run before the deck is updated.

`--json` prints the same as JSON.

## Connecting what a deck already shows

<!-- TODO: needs human review -->

A deck made the usual way,
with plots pasted in, tables typed out, and numbers copied into sentences,
can be connected to the project without putting anything in again:

```sh
calkit office connect-pptx slides/deck.pptx
```

It finds:

- Pictures with the same image as one of the project's figures,
  including ones PowerPoint compressed.
- Tables with the same cells as a CSV or TSV file.
- Numbers matching a value in a results file as it's formatted,
  e.g., 0.4537 shown as 0.45, which is linked with the format `.2f`.
  A text box showing only the number is linked whole,
  and one in a sentence becomes a field.

It lists what it found and connects it once you confirm,
or right away with `--yes`.
Anything matching more than one file,
e.g., two figures with the same image, is listed but not connected.
`--json` prints what matched without connecting anything.
The project's figures, tables, and results files are those it declares,
those detected in it, and those its stages write.

## Putting results in from PowerPoint

<!-- TODO: needs human review -->

In the Calkit add-in's task pane:

- **Insert** puts a figure, value, or table on the current slide,
  or in place of an empty placeholder that's selected,
  with a figure as big as fits inside it.
- **In text** puts a value at the cursor in a sentence, showing it right
  away.
  Since an add-in can't make or read the field that shows a value in a
  sentence,
  it's recorded in the text box's hidden tags, by its text and where it is.
  **Update** updates it from there,
  and the next `calkit office update-pptx` or export turns it into a field.
  Updating also records each field in those tags,
  so the add-in sees values linked any other way too.
  <!-- TODO: needs human review -->
  If its text is edited, Update says so rather than write over the edit;
  insert it again to link it.
- **Update all** updates each shape from its own project,
  as `calkit office update-pptx` does.
  It first checks whether anything shown is out of date in its project,
  e.g., "3 of 8 out of date in alice/wake".
  **Run & update** runs only the stages behind those shapes,
  in each project on this machine, and then updates the deck,
  and **Update anyway** uses the files as they are.
  Nothing runs without asking.
  If what's shown isn't committed afterwards, **Save** saves its project
  and records the commit.
- Selecting a linked shape shows its project, version, and the stage that
  makes it, whether there's a newer version,
  and whether it's out of date in its project.
- **Find components**, with a project on this machine, finds what the deck
  shows from the project as `calkit office connect-pptx` does,
  for the deck as it's open, unsaved changes included,
  with each match to check before connecting it.

## Exporting a deck in the pipeline

A [`pptx-export` stage](pipeline/index.md#pptx-export) exports a deck to
PDF, or a slide to a figure,
with LibreOffice or PowerPoint:

```yaml
pipeline:
  stages:
    export-deck:
      kind: pptx-export
      source_path: slides/deck.pptx
      outputs:
        - slides/deck.pdf
```

The files the deck's shapes are linked to are the stage's inputs,
read from the deck itself,
so the PDF is exported again after any of them change,
and they're put in place before it's exported,
so it always shows the latest,
even if the deck itself wasn't updated.
Shapes from other projects are exported as the deck shows them.

<!-- TODO: needs human review -->

## Seeing what a deck shows

The connections view in the VS Code extension,
and `calkit describe connections`,
show each deck with the figures, values, and tables it's linked to,
wired to what makes them,
and mark a link to a file with no origin,
e.g., one that doesn't exist and no stage makes,
as missing.
A deck no stage exports is shown too, as edited in PowerPoint,
if it's listed in `calkit.yaml`'s `presentations`,
or kept in Git or DVC with at least one link.
Whether such a deck's values are current isn't shown;
`calkit office check-pptx` says.

<!-- TODO: needs human review -->

## Working with projects on this machine

Calkit's PowerPoint add-in works with projects checked out on your
machine, through a small link Calkit runs there,
and reads any others from the hub, which you sign in to for those.
A presentation saved in a project's folder uses that project.
For one saved elsewhere, select from those `calkit list projects` shows,
i.e., the ones directly in `~/calkit` or `~/dev`, or on the hub.
Set it up once with:

```sh
calkit office link install
```

or by passing `--office` to the
[installation scripts](installation.md).

This:

- Makes a certificate for `localhost` and asks your machine to trust it,
  since the add-in can only reach the link over HTTPS.
  If the add-in's dev setup already made one,
  in `~/.office-addin-dev-certs`, that's used instead.
  On Linux, it prints how to trust it.
- Installs the add-in in PowerPoint from the hub, or from the manifest
  given with `--manifest`, which can be a path or URL.
- Starts the link, and starts it again at each login,
  and whenever Calkit is upgraded.

Restart PowerPoint afterwards.
`calkit office link status` says whether it's all set up
and the link is running the Calkit installed.
Running `calkit office link install` again restarts the link,
without asking to trust the certificate again.
`calkit office link uninstall` undoes all of it.
To run the link yourself instead, run `calkit office link start`.

The link listens on https://localhost:43117 and only answers the add-in,
i.e., HTTPS pages from calkit.io, the hub you use, or the add-in's
dev server, plus any origins listed, comma-separated,
in the `CALKIT_OFFICE_ORIGINS` environment variable,
and only the requests the add-in sends.
For a deck open in PowerPoint that's in a project here, it lets the add-in
see which project and stages it belongs to, read the project's files,
add a stage exporting the deck to PDF, list it as a presentation,
run the pipeline, and save, as the browser extension does for Overleaf.

## Editing in other apps

<!-- TODO: needs human review -->

PowerPoint keeps links, including values in sentences,
when it saves a deck.
LibreOffice drops them when it saves,
though the slides look the same afterwards,
so edit linked decks in PowerPoint.

In case one is saved in LibreOffice anyway,
Calkit also puts each shape's link in its name,
which LibreOffice keeps and PowerPoint's selection pane lists,
e.g., "figures/cp-curve.png (calkit://...)" rather than "Picture 2".
A name you've given a shape is left alone,
so its link isn't backed up.
Those links come back the next time Calkit updates the deck,
but values in sentences don't,
and Calkit warns when it updates, checks, or exports a deck that lost links.
To get the rest back, go back to a version of the deck from before,
or [connect what it shows](#connecting-what-a-deck-already-shows) again:

```sh
calkit office connect-pptx slides/deck.pptx
```

Do so before running the pipeline again,
since a figure or value that has changed in the project
no longer matches what the deck shows.

## Asking an agent to build a deck

A coding agent can build a first draft of a deck from a project's results,
with every figure, value, and table linked,
which you then edit in PowerPoint like any other.
With the Calkit [agent plugin](ai-tools.md) installed,
ask for it with `/calkit:build-pptx`, or in your own words, e.g.:

> Build a 10-slide deck at `slides/progress.pptx` for our sponsor on the
> results since March: the monthly gain figure, the headline gain and its
> uncertainty as values, and the monthly table.
> Link everything to the pipeline's outputs with Calkit, and add a stage
> exporting it to PDF.

Without the plugin, tell it what it needs to know:

> Make the deck with python-pptx.
> Link each picture, text box, and table to the file it shows by making
> its alt text title `calkit:`, the file's path from the project root,
> and its kind,
> e.g., `calkit:figures/gain.png?kind=figure`,
> `calkit:results/gain.json?kind=value&key=pct&format=.1f` for a value,
> or `calkit:results/monthly.csv?kind=table` for a table,
> with settings URL-encoded,
> and type values inside sentences as
> `{{calkit:results/gain.json?kind=value&key=pct&format=.1f}}`.
> Then run `calkit office update-pptx` on it,
> and add a `pptx-export` stage for its PDF.

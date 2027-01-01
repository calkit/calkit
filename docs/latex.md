# LaTeX documents

LaTeX is a longstanding favorite typesetting system for technical
documents, and its math syntax has become the de facto standard.
It's also a great choice to use in a Calkit pipeline to produce
papers and theses since it can easily include figures, tables, and
even numerical result values produced in other stages,
so there's no need to copy/paste them in, like you might in
like Microsoft Word.

For one-off compilation,
Calkit offers a `calkit latex build` command,
which will invoke `latexmk`, optionally using one of the
project's [environments](environments.md):

```sh
calkit latex build paper/main.tex --env tex
```

Without `--env`, a document a pipeline stage builds is built as that
stage does, i.e., in its environment and with its options.
Otherwise, `latexmk` is called directly
if it's installed on the system, and in Calkit's TinyTeX/TeXlive
container if it isn't.

## Adding a document to the pipeline

If your project involves more than just writing,
you'll likely have other stages that create figures and results.
Tie these all together by
adding the document to the [pipeline](pipeline/index.md) as a `latex` stage,
and `calkit run` will rebuild it whenever the source or any of
its inputs change, skipping if not:

```sh
calkit new latex-stage --name paper --target paper/main.tex --environment tex
```

which writes into `calkit.yaml`:

```yaml
pipeline:
  stages:
    paper:
      kind: latex
      environment: tex
      target_path: paper/main.tex
```

<!-- TODO: needs human review -->

## Previewing in VS Code

`calkit run` brings everything the document depends on up to date first,
which can take a while.
To see how a change to the document looks,
use the "Preview PDF" button in the editor toolbar for a document a `latex`
stage builds.
It builds the document the way its stage does, in the stage's environment,
with the figures and other inputs as they are, without running the stages
that make them.
The PDF goes where the stage puts it,
and the stage still shows as out of date until `calkit run` builds it,
if the document or its inputs changed.
It won't start while the pipeline is running.

For a project whose documents build with a
[TeX Live environment](environments.md#tex-live),
`calkit update vscode-config` sets up LaTeX Workshop to build them that way,
so it also previews each time you save,
and "Preview PDF" uses the same build.
Otherwise, LaTeX Workshop builds on save with its own settings,
and "Preview PDF" builds in a terminal.
LaTeX Workshop looks for every document's PDF in one place:
if all the `latex` stages set the same `output_dir`, it looks there,
so a document no stage builds won't show in its viewer;
otherwise, it looks beside each document,
so a stage that puts its PDF elsewhere won't.

## Using a template

To start a new document from scratch, `calkit new publication` writes the
source files, the environment, and the stage in one go.
For example, this command will start a journal article using the
Journal of Fluid Mechanics (JFM) template in a folder called `paper`:

```sh
calkit new publication paper \
    --template latex/jfm \
    --stage paper \
    --environment tex \
    --kind journal-article \
    --title "A cool paper"
```

Available templates are `latex/article` (generic), `latex/ieee-conference`
(IEEEtran), `latex/jfm` (Journal of Fluid Mechanics), `latex/pnas`
(Proceedings of the National Academy of Sciences), and `latex/report`
(chapters, for a thesis or technical report).

<!-- TODO: needs human review -->

The environment created is a [TeX Live environment](environments.md#tex-live),
which downloads the packages a document uses the first time it's built.

<!-- TODO: needs human review -->

For a template whose class loads packages a build may not detect,
e.g., `latex/pnas`, which uses Helvetica and English hyphenation,
the environment lists them under `packages` from the start.

## Packages

Calkit's LaTeX image includes the packages used by common journal classes
and most papers,
which makes it a fraction of the size of a full TeX Live distribution.
If a document uses a package the image doesn't include,
`calkit latex build` will install it the first time it's needed.
Installed packages are kept in the project in `.calkit/local/texmf`,
which is ignored by Git,
so they don't need to be installed again on the next build.

<!-- TODO: needs human review -->

Packages are only installed automatically in a
[TeX Live environment](environments.md#tex-live),
whose lock gains them,
or a Docker environment built from Calkit's image.
With no environment specified and no stage building the document,
`calkit latex build` uses the LaTeX installed on your machine if there is
one, and otherwise a TeX Live environment Calkit keeps for the machine
in `~/.calkit/texlive`.
For other images or a LaTeX distribution installed on your machine,
you'll need to install packages the usual way.

## Inputs

A document's class, style, bibliography, and figure files
need to be declared as inputs to its pipeline stage.
`calkit new latex-stage` and `calkit new publication`
scan through the document and
add the ones that live in the project, following `\input`, `\include`, and
any class or style file that loads others.
Pass `--no-detect-inputs` to turn this off, and `--input` to add more.
`calkit xr` detects the same inputs when the command it wraps builds a
document.

<!-- TODO: needs human review -->

`calkit.sty` and the `_calkit` folder beside the document aren't inputs,
since Calkit writes them for the build.

The stage also depends on whatever the document includes this way when the
pipeline is compiled, declared or not,
so a figure added later, e.g., on Overleaf, rebuilds the paper when it
changes.
Declaring them still matters for the web app's in-browser editor,
which loads exactly what the stage declares.

## Including project components

A document can include figures, tables, and result values from anywhere in
the project by their path, with the commands the `calkit` package:

```latex
\usepackage{calkit}
...
The error falls to \ckvalue[.2f]{results/metrics.json}{rmse}.
\ckfigure[width=0.7\textwidth]{figures/plot.png}
\cktable{tables/summary.tex}
```

<!-- TODO: needs human review -->

- `\ckvalue[format]{path}{key}` prints a value from a JSON, YAML, or TOML
  file.
  Keys are separated by dots to reach into nested values, e.g., `fit.slope`.
  For a value saved from a notebook cell, use the notebook's path,
  e.g., `\ckvalue[.3f]{fit-rates.ipynb}{k_25}`.
  See [saving values from cells](notebooks.md#saving-values-figures-and-tables-from-cells)
  for more info.
- `\ckfigure[options]{path}` includes a figure, with the same options as
  `\includegraphics`, and optionally the Google file it's exported from,
  e.g., `google-slides=<URL>`;
  see [Google Workspace](google-workspace.md#showing-one-in-latex-quarto-or-myst).
- `\cktable[options]{path}` includes a table a stage writes,
  as LaTeX, or as a CSV or TSV file, which it lays out as a `tabular`
  (see [below](#tables-from-csv-files)).
- `\ckinclude{path}` includes any other LaTeX a stage writes,
  e.g., a sentence that reports several results.
  `\ckinclude[fragment=name]{path}` includes only part of a file
  (see [below](#including-part-of-another-document)).

Paths are relative to the project, not the document's working directory,
so nothing needs copying into the document's folder,
and no `map-paths` or `json-to-latex` stages are needed.
A figure, table, or included file can be named without its extension,
as with `\includegraphics` and `\input`.
Paths outside the project, or with `..` in them, aren't read.
Before running or checking the pipeline, and before each
`calkit latex build`, Calkit copies what a document that loads the package
includes into a `_calkit` folder beside it, writes the values it uses to
`_calkit/values.tex`, and puts `calkit.sty` next to the document.
A document that doesn't load it gets none of these.
Neither is committed to Git, since Calkit writes them at pipeline
compilation time.
With `\usepackage[links]{calkit}`, values and figures in the PDF
link (with `hyperref`)
to the project's page on Calkit to allow inspection of its origin
or provenance, e.g., the pipeline stage that produced it.
Captions link too, in a `figure` or `table` environment around a
`\ckfigure` or `\cktable`, or in the LaTeX that `\cktable` or `\ckinclude`
brings in.

The document's stage depends on everything it includes this way,
without any of it being listed as an input,
so `calkit run` builds the document after the stages that produce what it
includes, and again whenever one of them changes.
Calkit finds them by reading the document and the files it inputs,
so a command inside a macro of your own, e.g., one that takes the key as
an argument, isn't seen.

Anything not in the project yet, e.g., a figure the pipeline hasn't made or
a path with a typo, prints as **??** with a warning rather than failing the
build.

These commands are optional.
`\includegraphics` and `\input` work as usual for files in the document's
folder.

<!-- TODO: needs human review -->

A value quoted from a reference rather than computed by the pipeline is
written `\ckrefval[format]{citation key}{name}`, from what `calkit.yaml`
records for the reference.
See [quoting values from references](references.md#quoting-values-from-references).

### Including part of another document

<!-- TODO: needs human review -->

Text that belongs in more than one document, e.g., an abstract in both a
paper and a poster, can be written in one of them and included in the other.
Mark it as a fragment where it's written:

```latex
\begin{ckfragment}{abstract}
We find an error of \ckvalue[.2f]{results/metrics.json}{rmse}.
\end{ckfragment}
```

It prints as it would without being marked.
Then include it by name, with the path from the project's folder:

```latex
\ckinclude[fragment=abstract]{paper/main.tex}
```

The including document's stage depends on the fragment,
not the rest of the file, so only a change to the fragment rebuilds it,
unless another stage writes the file or it's stored with DVC.
The values, figures, and tables the fragment shows with Calkit's commands
come along, and so do the fragments it includes.
Anything else it uses, e.g., a file it names with `\includegraphics`,
a package, a macro, or a citation, has to work in both documents.
A path in one of those is from the folder of the document being built.

A fragment can be part of a sentence or many paragraphs, and can hold others.
Its name can have letters, digits, `.`, `_`, and `-`,
and must be unique in a file, which must be UTF-8.
Like any LaTeX environment, it can't cross the ends of another,
and a macro defined or font changed in it only applies within it.
Write the environment out where it's used, rather than in a macro of your own,
since Calkit finds fragments by reading the file.

If there's no such fragment, or the file's fragments can't be read,
e.g., because one isn't ended, it prints as **??**,
and the build says what's wrong.

### Tables from CSV files

<!-- TODO: needs human review -->

A CSV or TSV file a stage writes can go straight into the document,
with its first row as the headings:

```latex
\begin{table}
  \centering
  \caption{Samples in each voltage range.}
  \cktable[
    headers={Voltage range, Samples, Percent (\%)},
    formats={, d, .1f}
  ]{tables/summary.csv}
\end{table}
```

Text is printed as it is, with characters LaTeX treats specially escaped,
and numbers are formatted like `\ckvalue`'s, in columns aligned right.
The options are:

- `format`: how to format every number, e.g., `.2f`.
- `formats`: how to format each column's numbers, in order,
  e.g., `{, d, .1f}`, an empty one using `format`.
  One with a comma, e.g., `,.0f`, goes in braces, e.g., `{{,.0f}, .2f}`.
- `header`: `false` for a file whose first row isn't headings,
  e.g., one MATLAB's `writematrix` wrote,
  which then has none unless `headers` gives them.
- `headers`: headings to show instead of the file's, in order,
  as LaTeX, e.g., `{Case, $\bar{x}$ (m)}`,
  an empty one keeping the file's.
  One with a comma goes in braces.
- `colspec`: the `tabular` column spec, e.g., `lrr`.
- `rows`: how many rows to show, 100 by default, or `all`,
  with a note under the table when it's cut short.

Rules are `booktabs`' if the document loads it, else `\hline`.
Calkit writes the table's cells to `_calkit/values.tex`,
so changing the options, e.g., on Overleaf,
needs nothing brought in again.

### Formatting values

The document formats numbers when it compiles, with the
[siunitx](https://ctan.org/pkg/siunitx) package,
so a changed format takes effect on the next build, including on Overleaf.
A format is either a Python-style format spec, which Calkit translates,
or siunitx options:

| Format                                 | Meaning                      | Example                   |
| -------------------------------------- | ---------------------------- | ------------------------- |
| `.2f`                                  | Decimal places               | 0.123456 → 0.12           |
| `.3g` or `.3`                          | Significant figures          | 0.123456 → 0.123          |
| `.2r`                                  | Significant figures, in full | 868.37 → 870              |
| `.2e`                                  | Scientific notation          | 0.000123456 → 1.23 × 10⁻⁴ |
| `.2m`                                  | Scientific notation, as math | 0.000123456 → 1.23 × 10⁻⁴ |
| `d`                                    | Whole number                 | 42.7 → 43                 |
| `,d`, `,.2f`, etc.                     | Thousands grouped by commas  | 1234567 → 1,234,567       |
| `.1\%`                                 | Percentage                   | 0.3087 → 30.9%            |
| `+.3f`, `+.0\%`, etc.                  | Sign shown for positive too  | 0.13 → +0.130             |
| `round-mode=places, round-precision=1` | siunitx options              | 0.123456 → 0.1            |

<!-- TODO: needs human review -->

As in Python, digits are only grouped with a comma,
and `g` switches to scientific notation for very large or small numbers.
A format not in the table, e.g., `.2q`, prints the number unformatted,
with a warning when Calkit brings the document's components in.
Unlike Python, it keeps zeros left by rounding, e.g., 2.501 → 2.50.

<!-- TODO: needs human review -->

`r` rounds to significant figures too, but always writes the number in
full, e.g., 868.37 → 870 and 0.0123 → 0.012 with `.2r`,
where `.2g` would write 8.7 × 10².
It isn't one of Python's types, but comes from
[d3-format](https://d3js.org/d3-format), which extends Python's.
Markdown, Quarto, Google Docs and Slides, and question answers take it too.

<!-- TODO: needs human review -->

`m`, for math, is the same as `e` in LaTeX, where siunitx always writes
scientific notation with × and a raised exponent.
It's for documents where `e` would write, e.g., 1.23e-04:
Markdown, Quarto, MyST, and question answers write it as inline math,
e.g., `$1.23 \times 10^{-4}$`,
and Google Docs and Slides as text, e.g., 1.23 × 10⁻⁴.
A table a notebook saves with it is math in LaTeX or Markdown,
and text in a CSV file.
Inline math shows wherever the Markdown is rendered with math, e.g.,
on GitHub, but not by every Markdown renderer.
Like `r`, it isn't one of Python's types.
Unlike `e`, it can't be padded to a width, since math isn't laid out in
characters.

<!-- TODO: needs human review -->

A percentage is written `\%` in the format, e.g.,
`\ckvalue[.0\%]{results/shares.json}{pacific}`, since `%` starts a comment
in LaTeX.
As in Python, the value is multiplied by 100 and written to fixed places
with a percent sign, e.g., 0.3087 → 31% with `.0\%`,
so a share the pipeline writes as a fraction needn't be converted.
Elsewhere, e.g., in Markdown, Quarto, and question answers, it's written
`.0%`, as in Python.

Without a format, siunitx's defaults apply, which print every digit,
grouped in threes with thin spaces, e.g., 0.123 456.
To set a default for the whole document, use `\sisetup`, e.g.,
`\sisetup{round-mode=figures, round-precision=3}`.
A value that isn't a number, e.g., a name, prints as it is.

<!-- TODO: needs human review -->

A number prints in the font of the text around it, e.g., bold in a heading,
with a minus sign rather than a hyphen.
For the math font, put it in math, e.g.,
`$x = \ckvalue[.2f]{results/metrics.json}{x}$`,
since `\sisetup` can't change the font of Calkit's numbers.

`\ckvalue` can't go inside siunitx's own commands or an `S` column, since
those read their argument as a number.
For a value with units, write the unit after it, e.g.,
`\ckvalue[.2f]{results/metrics.json}{speed}~\unit{\metre\per\second}`.

### Checking document values

<!-- TODO: needs human review -->

A number typed into a document can be a typo,
or go stale when the pipeline runs again.
To check that every value has a defined origin, run:

```sh
calkit check document values paper/main.tex
```

A value has one if the document reads it:

- with `\ckvalue` from a file in the project,
  e.g., a result the pipeline writes, or a setting in a config file
- with `\ckrefval` from a reference

Any other number is typed, and the check fails if there are any,
except on lines ending in a `% calkit: ignore` comment,
which says a number doesn't need an origin, e.g., "we ran 3 cases".
On the line where a table starts, i.e., `\begin{tabular}`,
the comment ignores the whole table.

This is stricter than the [browser extension](browser-ext/index.md),
which on Overleaf only marks typed numbers that look like results,
e.g., decimals and percentages, but not plain whole numbers.
The same comments ignore numbers in both.

The path can also be a PDF a LaTeX stage builds.
Without one, every LaTeX document that's a publication
or built by a stage in `calkit.yaml` is checked.
The files a document inputs, includes, or imports are read too.

Each typed number is matched to what it could be read from,
i.e., the JSON, YAML, and TOML files the pipeline writes,
and the values notebook stages save from their cells:

- **Matches**: a pipeline value rounds to it as shown,
  e.g., 0.56 for 0.5609, with the `\ckvalue` that would show each candidate,
  e.g., `\ckvalue[.2f]{fit.ipynb}{slope}`.
  A short number can match by chance, e.g., 20 for 19.6,
  so check it's the value meant.
- **Mismatch**: a pipeline value nearly rounds to it,
  e.g., 235 where the pipeline says 235.85, which rounds to 236.
  It's likely a typo, a value truncated rather than rounded,
  or one copied before the pipeline last ran.
- **No match**: nothing the pipeline saves comes close.
  If it's a result, have a script or notebook in the pipeline save it,
  so `\ckvalue` can read it.
  If a notebook printed it, its cell is shown.
  Thresholds, e.g., "under 1\%", aren't matched,
  since a value near one says nothing about it.

To go through them, run:

```sh
calkit fix document values paper/main.tex
```

This is the same as `calkit check document values --fix`.
For each number, it shows the line it's on, and asks whether to replace it
with one of the candidates, ignore it, or leave it unchanged.
Choosing one a notebook printed also adds its variable to the
[values the notebook's stage saves](notebooks.md#saving-values-figures-and-tables-from-cells),
so run the pipeline afterwards.
Ignoring a number on a line with others breaks the line,
so the comment applies only to that number.
This doesn't change the built document.
Without a terminal, only clear matches are replaced,
i.e., those shown to within 1%, e.g., 0.56 or 868 but not 41.
The document loads the `calkit` package if it didn't.

Comments, the preamble other than an abstract, citations, cross-references,
options, years, days of a month, names, e.g., GPT-4,
journal metadata, e.g., `\orcid`,
and numbers naming, e.g., a figure or section, are skipped.
Use `--ignore-small-integers` to skip integers from 1 to 9,
or `--ignore-math-integers` to skip integers in math mode.
Add `--json` for the full report.

`calkit check repro` counts these too, but doesn't fail for them.
To list them, use `calkit check repro -c document-values`.

## Build dates

pdfTeX writes the build time into the PDF,
so building the same document twice produces two different files,
and each rebuild writes a new hash to `dvc.lock`,
even if the document didn't change.

To avoid this, Calkit sets the build date to that of the last commit
that modified the document's directory.
This way the date is still meaningful,
and the PDF won't change until the document does.
If there are uncommitted changes, the current time is used instead.

## Comparing revisions

A LaTeX PDF output is stored/tracked with DVC by default
(controlled with the `pdf_storage` key), so a pull request shows its pointer
file changing and nothing about the document itself.
Calkit can mark up one revision of a document against another with
`latexdiff`, so additions and deletions appear where they happen.
Each side's [project components](#including-project-components) are read
from its own revision, so a changed value, figure, or table is marked too.

List the comparisons a document should keep in its `latex` stage
under the `diffs` list:

```yaml
pipeline:
  stages:
    paper-1:
      kind: latex
      environment: tex
      target_path: pubs/paper-1/main.tex
      diffs:
        - main # what this branch changes, for reviewers of the PR
        - [paper-1-submitted, paper-1-v2] # what the referees were sent
```

`calkit run` builds each one alongside the document.
They're stage outputs, so they're tracked, pushed, and pulled with the rest
of the project, and the
[browser extension](browser-ext/index.md) can show them on the pull request
they belong to.

`latexdiff` ships with TeX Live, so an environment that can build the
document can usually diff it too.

### For pull request reviewers

A single revision is compared against the working tree,
which is what the document itself is built from,
so `- main` means "what this branch changes, against the `main` branch".
That's the diff you'd want to see for a pull request,
and it will be rebuilt by the pipeline whenever the PR or `main` changes.
Since it reads the working tree, you can make an edit, run the pipeline to
check both the document and its diff, and commit them together.

A branch named in `diffs` means the local branch, like it does everywhere
else in the pipeline.
If it's behind its remote-tracking branch,
e.g., because it was updated on GitHub and fetched but never checked out,
Calkit prints a warning with the command to update it.

On the default branch, `main` and `HEAD` are the same commit, so the
comparison comes out empty and the diff will show no changes.
Running the pipeline in CI on pushes to the default branch keeps it current;
the [run action](https://github.com/calkit/calkit/tree/main/actions/run) does that
in its example workflow, and saves the result.

<!-- prettier-ignore -->
!!! note

    Comparing revisions needs those revisions in the clone, and
    `actions/checkout` fetches a single commit by default, which leaves
    `calkit run` reporting `Git ref 'main' was not found`.
    Set `fetch-depth: 0` on the checkout step for a project that builds
    diffs.

### For journal referees

A revision round is a comparison between two tags, so name both:

```yaml
diffs:
  - [paper-1-submitted, paper-1-v2]
```

Both references are static, so the diff is compiled once.
That matters for a file you've already sent someone: LaTeX writes a
timestamp into every PDF, so rebuilding from identical sources would produce
a different file.

Before sending the paper back for the next round of reviews, create a
[release](releases.md) for the document:

```sh
calkit new release pubs/paper-1/main.pdf --name paper-1-v2
```

A release name becomes a Git tag, and tags belong to the whole repo, so name
them after the document as well as the round.
A project with two papers in it can't have both call their second round
`v2`.

A release stores a frozen copy named `{project}-{document}-{release}.pdf`,
which is what you want on a file about to be emailed to an editor.
For a DVC-tracked file that copy is a pointer to content already stored, so
keeping it costs nothing.

A release covers one path, so archiving the diff means a second release
naming its directory.
Bundling everything a publication needs into a single release is
possible with the `--pipeline` option,
which creates a standalone pipeline for the LaTeX stage and everything
it depends on upstream.

### Where diffs are stored

Each comparison gets a directory named after what it compares, with the
document's own path inside it:

| Diff                              | File                                                                      |
| --------------------------------- | ------------------------------------------------------------------------- |
| `main`                            | `.calkit/latex-diffs/main/pubs/paper-1/main.pdf`                          |
| `[paper-1-submitted, paper-1-v2]` | `.calkit/latex-diffs/paper-1-submitted..paper-1-v2/pubs/paper-1/main.pdf` |

`diff_pdf_storage` on the stage chooses between DVC and Git for them, like
`pdf_storage` does for the document itself.

### Figures, tables, and build settings

Each side of a comparison is built from its own revision, including
figures and tables tracked with DVC.
Anything the stage lists in `inputs` that DVC tracks is fetched from the
cache, or a remote, as it was at that commit.
A figure that changed is shown both as it was and as it is now, using
`latexdiff`'s `--graphics-markup=both`.
To show only the new version, set `--graphics-markup=new-only` in
`latexdiff_args`.

The diff is built the same way as the document, with the stage's
`latexmkrc_path` and `latexmk_args`.
Options for `latexdiff` itself go in `latexdiff_args`:

```yaml
pipeline:
  stages:
    paper-1:
      kind: latex
      environment: tex
      target_path: pubs/paper-1/main.tex
      latexmkrc_path: pubs/paper-1/.latexmkrc
      inputs:
        - pubs/paper-1/figs
      diffs:
        - paper-1-submitted
      latexdiff_args:
        - --type=CFONT
```

A macro that wraps a block of the document, e.g., one that switches the
appendix to a single column, is expanded before comparing,
so what it wraps is marked up like the rest of the document.

To post-process the marked-up document before it's built,
set `diff_filter` to a Python script that reads it on stdin and writes the
result to stdout, e.g., to drop changes that only replace text with the
equivalent glossary entry:

```yaml
pipeline:
  stages:
    paper-1:
      kind: latex
      environment: tex
      target_path: pubs/paper-1/main.tex
      diffs:
        - paper-1-submitted
      diff_filter:
        kind: python-script
        script_path: scripts/glossary-filter.py
```

By default the script runs with Calkit's own Python,
so it can only use the standard library and Calkit's dependencies.
To run it in one of the project's environments instead,
set `environment` on the filter, and pass any arguments with `args`.
The script is a dependency of the diff stage, so changing it rebuilds the
diff.

If LaTeX reports errors building the marked-up document but still produces
a PDF, the diff is kept and the errors are shown in a warning.
Some of these errors come from the document itself, and can be hidden when
building it normally, e.g., by an aux directory kept between runs,
so check that the document builds from an empty aux directory.

### Running diffs

Each comparison is its own pipeline substage, named after the document's
stage and what it compares, e.g., `paper-1-diff-paper-1-submitted`, so it
can be run by itself.
To run all of a document's comparisons:

```sh
calkit run paper-1.diffs
```

To see which diffs the pipeline keeps, and whether each is up to date,
stale, or not built yet:

```sh
calkit list latex-diffs
```

To open one, name it by its stage, the document, or the revision it compares
against:

```sh
calkit show latex-diff paper-1-submitted
```

From a VS Code terminal it opens in the editor, and otherwise in the system's
PDF viewer.
Pass `--run` to build it first if it's stale or hasn't been built.

In VS Code, the Calkit sidebar lists each diff under its stage and its
publication, marked as up to date, stale, or not built,
with a button to build it.
Clicking a built diff opens it.
The diff button in the editor toolbar, shown for a `.tex` file or a PDF a
`latex` stage builds, lists the pipeline's diffs for that document too.
A diff that's already built opens straight away,
and one that's stale is rebuilt after it opens, with the viewer reloading when
it's done.

The toolbar also has a button to switch between a `.tex` file and the PDF its
stage builds in the same tab, as well as LaTeX Workshop's button that opens
the PDF beside it.

### Comparing on demand

To compare against a revision that isn't in the pipeline's `diffs`,
`calkit latex diff` runs a comparison on demand,
and with no `--to` option specified, the comparison is the working copy:

```sh
calkit latex diff pubs/paper-1/main.tex --from main
# .calkit/local/latex-diffs/main..working/pubs/paper-1/main.pdf
```

Those diffs can't be reproduced from two revisions, so they're not tracked,
ending up in the project's `.calkit/local` directory.
With no `--from` it compares against the merge base with the default
branch--typically `main`.
If a `latex` pipeline stage builds the document,
the diff is built with the stage configuration, i.e.,
its environment, settings, and inputs,
so the diff uses both revisions of the figures, tables, and results.

To see the .tex files sent into `latexdiff`, e.g., when the
marked-up document fails to build, pass `--keep-tex`,
or set `keep_diff_tex: true` on the stage.
The old, new, and marked-up `.tex` files are kept beside the diff PDF,
e.g., `main-old.tex`, `main-new.tex`, and `main-diff.tex`.

In VS Code, the Calkit extension's "Diff LaTeX Document Against..." command
does the same from the editor, and opens the result.

## Interoperability with Microsoft Word

For projects to be as inclusive as possible towards collaborators who
prefer Microsoft Word, Calkit has the ability to export Word documents
from LaTeX using Word's PDF converter to make them look as faithful as
possible using the `calkit latex to-docx` command.
After they've been marked up and commented on,
those contributions can be merged back into the .tex source,
including comments,
with `calkit latex merge-docx`.

See [this tutorial](tutorials/latex-word.md) for more.

## Comments

The Calkit LaTeX comment schema is designed to be portable and interoperable,
easy to read as plain text but simple enough to be written by and interacted
with graphically in any application.

A comment thread is delineated with a LaTeX comment starting with `COMMENT`
and the thread persists until the next non-commented line.
The first line contains metadata about the comment such as
whether or not it's resolved and if it's referring to a highlighted region
of text in the following block.
Each comment has an author name and optional email and timestamp.
Indentation is used to denote where each message starts and ends, and the
comment thread initiation metadata can span multiple lines if needed.
A highlight occurrence, `occ`, is assumed to be the first (0),
if omitted.
For example:

```latex
% COMMENT id=3f9a2c1b resolved=false highlight={text: "something", occ: 0}
%   Someone Name <email@mail.com> (2025-01-01 01:00):
%     This is a comment.
%   Person, Other:
%     That's a very good comment.
```

The metadata a thread can have:

- `id`: eight hexadecimal characters that identify the thread,
  so tools can find it after the lines around it change.
  A thread gets one the first time a tool edits it.
- `resolved`: `true` once the discussion is done.
  The thread stays in the source, so it can be reopened.
- `highlight`: the text in the following paragraph, as it reads in the PDF,
  that the thread is about, and `occ`, which occurrence of that text it is.
  Without a highlight, a thread is about the whole paragraph.
  With `detached: true`, the text is gone, so it's only shown as a quote,
  and the thread isn't about the paragraph below it.
- `issue`: the URL of an issue that mirrors the thread, e.g., on GitHub.
<!-- TODO: needs human review -->
- `assignee`: the one person who should address it,
by email or Calkit account name, e.g., from a comment assigned in Word or
Google Docs.
<!-- TODO: needs human review -->
- `overleaf`: the ID of the Overleaf comment thread it's kept in step with,
  set by the [browser extension](browser-ext/index.md#comments-on-the-pdf).

Tools keep any other metadata they don't recognize when they rewrite a
thread, so newer attributes survive older tools.

### From the command line

`calkit latex comments` reads and edits threads in place.
To list a document's threads, including those in files it inputs,
in the order they appear:

```sh
calkit latex comments list paper/main.tex --unresolved
```

To start a thread above the paragraph at a line, about some of its text:

```sh
calkit latex comments add paper/intro.tex --line 12 \
  --highlight "the wake recovers" -m "How quickly?"
```

This prints the new thread's ID, which `reply`, `resolve`, `reopen`,
and `delete` take with `--id`.
They also take `--line` with the number of any line in the thread:

```sh
calkit latex comments reply paper/intro.tex --id 3f9a2c1b -m "Within 3D."
calkit latex comments resolve paper/intro.tex --id 3f9a2c1b
```

Authors default to Git's `user.name` and `user.email`.
Pass `--json` to `list` or `add` for output other programs can read.

### In VS Code

The Calkit extension opens a `latex` stage's PDF in its PDF Review viewer,
which shows the document's threads as highlights on the PDF and in a side
panel, where they can be replied to, resolved, reopened, and deleted.
The Comments button shows how many are open, and hides or shows them.

Selecting text in the PDF offers to comment on it,
which writes a new thread into the source above that paragraph,
or to go to the source, which opens the `.tex` file with that text selected.
Right-clicking the PDF, or Cmd/Ctrl-clicking it, goes to the source too.
Cmd/Ctrl+Alt+Shift+J switches between a `.tex` file and its PDF,
at the cursor, and Cmd/Ctrl+F searches the PDF's text.

The viewer uses the SyncTeX file `latexmk` writes beside the PDF to find
where things are.
A PDF built elsewhere won't have one, e.g., one pulled from DVC,
so the viewer finds each paragraph by its text instead,
which can misplace a thread on a paragraph that's repeated word for word.

### On the Calkit Hub

On the Calkit Hub, comments on a publication that a `latex` stage builds
are stored the same way, in its `.tex` source,
so they show up for anyone who views the document,
whether in VS Code, from the command line, or on the hub.
A comment made on the hub is saved to the source on the branch being viewed.
Comments made while viewing a release or another past version go on a new
branch from it instead, with a pull request to bring them into the main
branch.

The hub's LaTeX editor shows the threads in the file being edited,
and comments made there are saved along with the file.

Comments made on the hub before it stored them in the source are listed as
kept on the hub, with a button to move them into the source.

When commenting on the hub, a thread can optionally also be posted as a
GitHub issue, which is linked from the thread's `issue` metadata.
Replies and resolving are copied to the issue,
and closing the issue resolves the thread.

# Typst documents

<!-- TODO: needs human review -->

[Typst](https://typst.app) is a typesetting system for papers, reports,
and slides, like LaTeX, but with a simpler syntax and compiles that take
milliseconds.
A `typst` stage compiles a Typst document to a PDF:

```yaml
pipeline:
  stages:
    paper:
      kind: typst
      target_path: paper/paper.typ
      environment: typst
```

The PDF goes beside the document, e.g., `paper/paper.pdf`, unless
`output_path` says otherwise, and is stored with DVC, or in Git with
`output_storage: git`.
Extra arguments for `typst compile` go in `args`,
e.g., `[--input, draft=true]`.
It compiles with the project's folder as Typst's root,
so a document can read any file in the project,
with a path starting with `/` for one relative to the project,
e.g., `#image("/figures/fit.png")`.

## Starting one

<!-- TODO: needs human review -->

`calkit new document paper/paper.typ --title "My paper"` writes a starter
with Calkit's library beside it.
Add `--template typst/ieee` for an IEEE paper, or `--template typst/arxiv`
for a preprint in the style of arXiv papers, each a starter for a template
on [Typst Universe](https://typst.app/universe).
For a publication, use `calkit new publication` the same way,
with `--kind`, e.g., `journal-article`.
`calkit new presentation` with `--kind slides` or `--kind poster`
starts from Calkit's slides or poster starter,
unless `--template` names another.
The hub's New document button on the Documents page does the same.

A new document gets a stage that compiles it, named for its folder,
e.g., `paper`, unless `--stage` names another,
in this machine's environment unless `--environment` names another.
Add `--no-stage` to leave it out, and add one later with, e.g.,
`calkit xr paper/paper.typ`.

## Which Typst is used?

<!-- TODO: needs human review -->

Typst is a single program, so the simplest way to pin its version is to
add `typst` to a Pixi or Conda environment, from conda-forge:

```yaml
environments:
  typst:
    kind: pixi
    path: pixi.toml
```

```toml
[dependencies]
typst = "*"
```

To use Typst installed on this machine instead, give the stage the
`_system` environment, and install it with `calkit install typst`,
which uses Homebrew on macOS, Pixi on Linux, and winget on Windows.
Packages a document imports, e.g., `@preview/cetz:0.3.4`, are downloaded
by Typst itself, at the version the import names.

## Values, figures, and tables from the pipeline

<!-- TODO: needs human review -->

Calkit's Typst library shows values, figures, tables, and other files from
anywhere in the project by their paths, as LaTeX's `\ckvalue` and
`\ckfigure` and Quarto's `ckvalue` shortcode and `ckfigure` divs do.
Import it at the top of the document:

```typst
#import "calkit.typ": ckvalue, ckrefval, ckfigure, cktable, ckinclude

The RMS is #ckvalue("results/metrics.json", "rms", format: ".3f")
over #ckvalue("metrics", "fit.n", format: ",d") samples.

#ckfigure("figures/fit.png", caption: [The fit.], width: 80%) <fig-fit>

As @fig-fit and @tbl-fits show, ...

#cktable("results/fits.csv", caption: [Each run's fit.], rows: 10) <tbl-fits>

#ckinclude("results/summary.typ")
```

Paths are relative to the project.
`ckvalue` takes a results file, JSON, YAML, or TOML, or the name of a
declared result, and a key, with dots to reach into nested values and
numbers to index lists, e.g., `fit.coeffs.0`.
Its `format` takes the same specs as the
[other document formats](latex.md#formatting-values), e.g., `.2f`, `,d`,
`.1%`, `.2r` for significant figures, `.2m` for scientific notation as
math, or a template, e.g., `{value:.1f} m/s`.
A notebook's path shows a value saved from one of its cells, e.g.,
`#ckvalue("fit.ipynb", "k_25", format: ".3f")`, and `ckrefval` a value
quoted from a reference, by its citation key and name,
as [quoting values from references](references.md#quoting-values-from-references)
describes.
`ckfigure` shows an image as a numbered figure, taking Typst's `figure`
options, and `cktable` a CSV or TSV file as a numbered table, up to `rows`
rows after its header (100 by default, or all with `rows: none`), with a
note when it's cut short.
`ckinclude` includes a Typst file's content, shows an image, and shows any
other file as text.
Each file they read is an input to the document's stage, as is any Typst
file it imports or includes, so the document compiles after the stages
that make them, and again whenever one changes.

<!-- TODO: needs human review -->

When the pipeline compiles, Calkit writes the library as `calkit.typ`
wherever the document, or a Typst file it includes, imports it from,
e.g., beside the document, but never over a `calkit.typ` it didn't write,
or one a newer Calkit wrote, which it warns you to upgrade to.
Keep it in Git, so the document compiles the same without Calkit, e.g.,
with `typst compile --root . paper/paper.typ` from the project's folder,
as long as the files it reads are on this machine.
A value without a format is written as the results file has it, except
that Typst reads some JSON numbers with 17 significant figures one unit
off in the last place.
A value that can't be formatted, e.g., with an unknown format code like
`.2q`, stops the document compiling, saying which.

## Editing on your machine

<!-- TODO: needs human review -->

Calkit recommends the [Tinymist](https://marketplace.visualstudio.com/items?itemName=myriad-dreamin.tinymist)
extension for VS Code, which previews a Typst document as you type.
Set its `tinymist.rootPath` setting to the project folder, as the stage
compiles, so paths to figures and results resolve.

## Editing on the hub

<!-- TODO: needs human review -->

A Typst document opens in the hub's document editor, from the Documents
or Publications page, or the file itself.
Typst compiles it in the browser, recompiling only what an edit changed,
so the draft updates as you type, without reloading.
Clicking a value, figure, or table opens where it came from, and anything
the pipeline hasn't made yet shows as missing rather than stopping the
draft.
Comments are saved in the document, as `// COMMENT` blocks above the
paragraph they're about.

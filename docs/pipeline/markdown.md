# Runnable Markdown

A Markdown file can declare pipeline stages and environments by annotating
its code blocks, so a README can be the source of truth for what it
documents.
Every annotated block is a real stage: it runs in a real environment, its
inputs and outputs are tracked, it is skipped when nothing it depends on has
changed, and what it prints can be written back into the file.
A README that drifts from the code becomes something Calkit can catch.

For a complete working project, see the
[runnable README example](https://github.com/calkit/calkit/tree/main/examples/markdown),
which you can create a copy of with:

```sh
calkit new project my-readme \
    --from https://github.com/calkit/calkit/examples/markdown
```

## Declaring the stage

A `markdown` stage in `calkit.yaml` stands in for however many stages the
file declares:

```yaml
pipeline:
  stages:
    README.md:
      kind: markdown
      target_path: README.md
```

`target_path` is the Markdown file.
The stage name can be anything, though keying it by the path reads well.
When the pipeline is compiled, the stage is replaced by one stage per
annotated block name, called `<stage name>/<block name>`,
e.g., `README.md/analysis`.
Those are what `calkit run` and the rest of the tooling see.

The quickest way to get here from a plain README is `calkit xr`,
described [below](#bootstrapping-with-calkit-xr).

## Annotating code blocks

An annotation is written after the language in a fence's info string.
Markdown renderers take the first token as the language and ignore the
rest, so the block still highlights as usual on GitHub:

````md
```python calkit stage name=analysis environment=py outputs=[data/data.csv]
import numpy as np

np.savetxt("data/data.csv", np.linspace(0, 1, 10))
```
````

The annotation is `calkit stage` followed by `key=value` attributes.
Values are YAML, so anything a stage accepts in `calkit.yaml` can be
written inline, e.g., `outputs=[{path: fig.png, storage: git}]`.
A boolean can be written either way: `always_run=true`, or just
`always_run`, since a bare key with no `=` means `true`.

Names are used as path components (for the script extracted from the block),
so they may only contain letters, digits, `.`, `_`, and `-`.

### Supported languages

A block's language decides how it is run and which kind of stage it
becomes:

| Fence language      | Stage kind      |
| ------------------- | --------------- |
| `python`, `py`      | `python-script` |
| `r`                 | `r-script`      |
| `julia`, `jl`       | `julia-script`  |
| `sh`, `bash`, `zsh` | `shell-script`  |
| `matlab`, `octave`  | `matlab-script` |

Blocks with no annotation are inert, whatever their language,
which is what makes it safe to keep shell instructions for the reader
and deliberately wrong examples in the same file.

### One stage across several blocks

Blocks sharing a stage name are joined, in document order, into one script.
This is what lets an example be narrated across several code blocks:

````md
First, build the data:

```python calkit stage name=analysis environment=py
x = [1, 2, 3]
```

Then do something with it, still in the same stage:

```python calkit stage name=analysis outputs=[out.txt]
open("out.txt", "w").write(str(sum(x)))
```
````

Attributes can be spread across the blocks;
setting one to two different values is an error.
All blocks of a stage must share a language.

### Directive comments

When a declaration gets too long to sit comfortably on the fence,
it can go in an HTML comment directly above the block instead,
which is invisible when the file is rendered:

````md
<!-- calkit stage name=example environment=py
     inputs=[data/one.csv, data/two.csv]
     outputs=[out.png] -->

```python
print("hello")
```
````

The comment attaches to the block immediately below it
(blank lines in between are fine).
Attributes can be split between the comment and the fence,
but setting the same one in both places is an error.

### Documenting annotations without declaring them

A longer fence can contain shorter ones, so examples of annotated blocks
can be shown inside a fence of four backticks without becoming stages.
That is how this page, and the example project's README, are written.

## Environments

A README says what its code needs by showing how to install it,
so that is what Calkit reads.
Annotate the install block with `calkit environment`:

````md
```sh calkit environment name=py python=3.13
uv add numpy matplotlib
```
````

The installer says which kind of environment it is:

| Install command                                    | Environment kind |
| -------------------------------------------------- | ---------------- |
| `uv add`                                           | `uv`             |
| `pip install`, `uv pip install`                    | `uv-venv`        |
| `conda install`, `conda env create`, `mamba`, ...  | `conda`          |
| `Pkg.add(...)` or `pkg> add` (Julia)               | `julia`          |
| `install.packages(...)`, `remotes::install_github` | `renv`           |

Every statement in the block must be an install for it to count.
Calkit resolves and locks the environment exactly as it would one written
out in `calkit.yaml`: the spec is written to `.calkit/envs/<name>/`
(committed, along with its lock file), and the environment entry is
written into `calkit.yaml` with a description saying where it came from.
The Markdown stays authoritative; those entries are rewritten on every
compile, and removed if the Markdown stops declaring them.

An environment can also be declared as a list of packages under a
directive comment, for a file that would rather not show a command:

```md
<!-- calkit environment name=py python=3.13 -->

- numpy
- matplotlib
```

The kind is inferred from the language of the stages using the environment
(`uv` for Python, `julia`, `renv` for R), or set with `kind=`.
Julia environments need a version, e.g., `julia=1.12`.

### Which environment a stage uses

A stage names its environment with `environment=`.
A file declaring exactly one environment doesn't have to name it on every
block.
Otherwise, blocks naming none use the `environment` set on the `markdown`
stage in `calkit.yaml`, which defaults to `_system`.

### Projects that install themselves

A package's README usually says to install the package itself:

````md
```sh calkit environment name=dev
pip install -e .
```
````

Read inside the package's own repository, that means the working tree,
and the project already describes that environment in its
`pyproject.toml` (or `Project.toml`, or `DESCRIPTION`).
So rather than generating a second spec, the environment points at the
project's own, and every stage using it depends on the package's source,
so editing the library reruns the examples that use it.
`uv sync`, `uv add <this package>`, `Pkg.develop(path=".")`, and
`renv::restore()` all say the same thing in their own languages.

An install that names the project's package _alongside_ other packages,
e.g., `Pkg.add(["ThisPackage", "SomethingElse"])`, gets a generated
environment containing the other packages, with the project's own coming
from the working tree (as a path dependency) rather than a registry.
Either way, stages using the environment depend on the package's source,
so editing the library reruns the examples that use it.

## Output blocks

What a stage prints can be written back into the file,
so the README's claims about what the code prints are what it actually
printed:

````md
```text calkit output stage=analysis
fitted quadratic coefficient: 1.974
n points: 50
```
````

After each run, the block's body is replaced with the stage's standard
output.
The content is also cached as a dependency of the stage,
so editing the block by hand makes the stage stale rather than leaving the
file quietly claiming something untrue.

<!-- TODO: needs human review -->

## Images from Google Workspace

An image exported from a Google Slides, Drawings, Docs, or Sheets file
is kept up to date by naming the file's URL in a comment just before it:

```markdown
<!-- calkit google-drawings-export https://docs.google.com/drawings/d/.../edit -->

![Setup](img/setup.png)
```

The comment names the kind of stage that exports the image,
which is the file's app:
`google-slides-export`, `google-drawings-export`, `google-docs-export`,
or `google-sheets-export`.
Calkit adds that stage,
named for the image, e.g., `README.md/setup`,
and that stage goes out of date when the file is edited in Google.
The image's extension says the format, e.g., a drawing can be exported to
PNG, JPEG, SVG, or PDF.
Its path is relative to the Markdown file, as with the image itself.

- Images are kept in Git, so they show wherever the file is rendered,
  e.g., on GitHub; add `storage=dvc` to keep one with DVC instead,
  or `storage=none` to leave it untracked.
- Images from the same Google file are exported by one stage.
  Give the comment a `name` to call that stage something else.
- The image can be a link, e.g., to the Google file,
  or an HTML `<img>` tag.
- A presentation's URL open at a slide, i.e., ending in
  `#slide=id.<slide ID>` as it is in the address bar,
  or a `slide=<slide ID>`,
  exports that slide alone, cropped to what's drawn on it,
  to a PNG or PDF.

In VS Code, the Markdown preview has an **Edit in Google Drawings** link
under each of these images, and the editor has one above the comment.
Once you've made your edit and come back to VS Code, the image is
exported again and the preview shows it.

See [Google Workspace integration](../google-workspace.md) for connecting
your Google account, which exporting needs.

## File-level settings

`inputs`, `always_run`, `frozen`, and `scheduler` set on the `markdown`
stage in `calkit.yaml` apply to every stage the file's code blocks declare
(a block's own `inputs` are added to the file's).
`always_run` and `frozen` apply to its images from Google Workspace too.
`outputs`, `iterate_over`, and `wdir` are not supported on the file as a
whole; declare them on the blocks.

## Values

Numbers in the prose can be kept current too, the way
[`json-to-latex`](index.md#json-to-latex) does for LaTeX.
A stage writes its results to a JSON file it declares as an output:

````md
```python calkit stage name=analysis environment=py outputs=[results.json]
json.dump({"rms": rms, "n": t.size}, open("results.json", "w"))
```
````

and the prose refers to values in it by key, between a pair of markers
that are invisible when rendered:

```md
The RMS is <!-- ckvalue results.json rms .4f -->0.2933<!-- /ckvalue -->
over <!-- ckvalue results.json n -->401<!-- /ckvalue --> samples.
```

A marker reads like a call: a results file, a key, and optionally a
format.
A value quoted from a reference uses `ckrefval` with its citation key and
name instead, e.g.,
`<!-- ckrefval liu2025 noise-sigma .2f -->0.10<!-- /ckrefval -->`; see
[quoting values from references](../references.md#quoting-values-from-references).

<!-- TODO: needs human review --> The spelling matches [`\ckvalue`](../latex.md) in LaTeX, so the

two sides of a project look the same.
After every run, the text between each pair is rewritten from the results
file, so the file says what was actually computed.

<!-- TODO: needs human review -->

Results files can be JSON, YAML, or TOML, read by their extension.
In a project without a pipeline, e.g., one whose results are imported,
`calkit update markdown` makes the same update.
Keys can be dotted to reach into nested objects and lists, e.g.,
`fit.coeffs.0`.
The format is a Python format spec like `.2%`,
or `.2r` for [significant figures in full](../latex.md#formatting-values),
or `.2m` for [scientific notation as math](../latex.md#formatting-values),
or a whole replacement field like `{value:,}`, quoted if it holds spaces;
without one, numbers read exactly as the results file has them.
Markers inside fenced code are examples and are left alone.

### Arguments, positionally or by name

The three arguments behave like a Python call's: positional in the order
above, or given by name, or positional ones first and then named. These
are the same value:

```md
<!-- ckvalue metrics rms .4f -->0.2933<!-- /ckvalue -->
<!-- ckvalue metrics rms format=.4f -->0.2933<!-- /ckvalue -->
<!-- ckvalue name=metrics key=rms format=.4f -->0.2933<!-- /ckvalue -->
```

The first argument is `path` or `name`, which fill the same slot. Giving
it positionally leaves Calkit to tell which it is: a declared result's
name wins, and anything else is read as a path. Naming it says outright,
so `path=metrics` is a file called `metrics` even when a result is named
that, and `name=metrics` fails if no result has the name rather than
looking for a file.

Filling a slot twice, putting a positional argument after a named one, or
naming an argument that is not one of the three is an error, so a mistake
is reported rather than quietly dropped.

### Naming a result instead of its path

A marker can name a result the project declares rather than its path:

```yaml
results:
  - name: metrics
    path: results.json
    stage: analysis
```

```md
The RMS is <!-- ckvalue metrics rms .4f -->0.2933<!-- /ckvalue -->.
```

The name is shorter than the path, so repeating it on every marker costs
less than it saves, and it keeps each marker self-contained: what a value
comes from is readable where the value is, not inferred from something
above it.
It also survives the file being renamed, and says which stage produces
the number.

### Many values from one file

<!-- TODO: needs human review -->

A `calkit values` block sets the results file for the markers inside it,
so each needs only its key:

```md
<!-- calkit values path=results.json -->

The RMS is <!-- ckvalue rms .4f -->0.2933<!-- /ckvalue -->
over <!-- ckvalue key=n -->401<!-- /ckvalue --> samples.

<!-- /calkit values -->
```

Inside a block, a marker naming no source takes the block's, with its
key given by name or as its only positional argument.
One that names its own source keeps it.
A block has to be ended with `/calkit values`, so where it stops is
written down rather than guessed.

### The longer form

<!-- TODO: needs human review -->

Markers can also be written with every argument named, with `format=` as a
whole replacement field rather than a bare spec:

```md
The RMS is <!-- calkit value key=rms path=results.json format="{:.4f}" -->0.2933<!-- /calkit value -->
```

In a `calkit values` block, `path=` can be left out.

### Formats in brackets

<!-- TODO: needs human review -->

A marker written with its format in brackets, as LaTeX's `\ckvalue[.4f]`
takes one, e.g., `<!-- ckvalue[.4f] metrics rms -->`, has the format moved
after the key whenever its value is updated.

## Freezing what a document shows

<!-- TODO: needs human review -->

Once a document has been sent to someone, e.g., as a report,
its values and figures should stay as they were
while the pipeline keeps running:

```sh
calkit freeze docs/report.md --ref v1.0
```

shows each as it was at a commit, tag, or branch,
by default the current commit,
and keeps saying where it came from:

```md
The RMS is <!-- ckvalue metrics rms .4f rev=1a2b3c4 -->0.2933<!-- /ckvalue -->.

<!-- ckfigure figures/power.png rev=1a2b3c4 -->

![Power](../.calkit/frozen/1a2b3c4/figures/power.png)

<!-- /ckfigure -->
```

- A frozen value is left as it is when values are updated,
  and doesn't make the document out of date.
- A frozen figure is shown from a copy in `.calkit/frozen`,
  which is like an internal release of the figure.
  Commit it along with the document, so it's right wherever that's read,
  e.g., on GitHub.
  Documents that show the same figure from the same commit share a copy.
- What's between the `ckfigure` comments is one image,
  whose path is up to Calkit.
  To show the figure from another commit, change `rev`,
  and `calkit run` or `calkit update markdown` writes the copy,
  points the image at it,
  and removes the one it replaces if no other document shows it.
- Images the project neither makes nor imports are left alone.
- The text can still be edited,
  and synced with [Google Docs](../google-workspace.md#freezing-a-document).
- What's added later isn't frozen until `calkit freeze` is run again,
  which leaves what's already frozen as it is.
- Text [included from other files](#including-text-from-other-files)
  can't be frozen yet.

`calkit unfreeze docs/report.md` lets them follow the project again,
and removes the copies no other document shows.

"Frozen" means the same everywhere in Calkit:
kept as it is, whatever it came from does since,
e.g., a [stage](index.md) with `frozen: true` isn't rerun.
A `ref` is a name for a commit, e.g., a branch or a tag, and can move,
while a `rev` is the commit itself.
So `calkit freeze` takes a `--ref`, and records the `rev` it was,
the same one a link in
[PowerPoint](../powerpoint.md#including-project-components) can have.
A lock file is something else:
it records the exact versions an environment resolved to.

## Including text from other files

<!-- TODO: needs human review -->

One file can show text that another holds, e.g., a paper showing a table
from the README, so the text is written once and the copy kept current.
The include is a pair of markers that Calkit fills in, the way it fills in
values:

```md
<!-- calkit include path=README.md section=results -->
<!-- /calkit include -->
```

Each marker is a comment on a line of its own, so both files stay plain
Markdown, readable on GitHub and in pandoc.
The path is from the project root, as a results file's is.
What's included is one of:

- `section=results`: the section under the heading whose anchor is
  `results`, as GitHub makes it from the heading's text, e.g.,
  `how-the-mean-is-computed` for `## How the mean is computed`, with
  `-1`, `-2`, etc. for a heading used before, or as given with pandoc's
  `{#results}` after the heading.
  It runs to the next heading at its level or above.
  The heading itself is left out, since the including file usually has its
  own; add `with-heading=true` to include it.
  `heading="Exact heading text"` finds the section by its text instead.
- `fragment=evaluators`: text the file marks as a fragment, for something
  that isn't a section of its own, e.g., one table in the middle of one:

  ```md
  <!-- calkit fragment name=evaluators -->

  | Evaluator | Objective |
  | --------- | --------- |
  | ...       | ...       |

  <!-- /calkit fragment -->
  ```

  A name can be marked only once in a file.

- With neither, the whole file.

`shift-headings=1` moves the included headings down a level, e.g., `##` to
`###`, and a negative number moves them up, but no higher than `#` or
lower than `######`.
Only ATX headings, the ones written with `#`, count as sections or are
shifted.

Calkit finds includes in the files of `markdown` stages.
Filling them in is the stage itself, named as it is in `calkit.yaml`,
alongside any the file's code blocks declare.
It has no outputs, and what the file includes are its inputs,
so when that text changes, `calkit status` lists the stage as stale:

```
Stale stages:
        readme:
          modified inputs:
            docs/install.md (section=install)
```

and `calkit run` fills it in.
Edits to the rest of the other file don't make it stale.
A file that only includes text needs no code blocks,
and one built into a PDF is filled in by the stage that builds it.

`calkit update markdown` does the same without running anything,
for any file it's given.

Edit the text in the file it's from, not the copy.
If the copy was edited since it was last committed or updated,
Calkit stops and says so rather than undoing the edit.
Make the edit in the other file instead,
then delete the text between the markers to have it filled in again.

In the copy:

- Relative links and images point at the same files from the including
  file, e.g., `figures/plot.png` in the README is `../figures/plot.png` in
  `docs/paper.md`.
  URLs, anchors, and absolute paths are left as they are.
- Value markers are kept and filled in the including file, from the same
  results files.
  A section or fragment in a `calkit values` block is copied into a block
  for the same file, so its markers still name it.
- Fragment and include markers are left out, and an include in what's
  included is filled in first. A file can't include itself, however
  indirectly.
- Blank lines set it apart, so pandoc reads it as blocks of its own even
  right after a paragraph.
- Code blocks are copied as written, but declare no stages in the
  including file: they belong to the file they're from.

When a markdown stage's file builds a PDF, the files it includes from are
its inputs, as are the results files and images of what it includes, so
editing the README rebuilds the paper.
`calkit update markdown --check` fails if a copy is out of date.
Markers in fenced code are examples and are left alone.

### Including a documentation page

<!-- TODO: needs human review -->

A README is often made from the project's documentation,
where links are to other pages of the site.
Give the site's address with `site-url`:

```md
<!-- calkit include path=docs/installation.md section=installation shift-headings=1 site-url=https://docs.example.org -->
<!-- /calkit include -->
```

- Links and images point at the site, e.g., `config.md#proxies` at
  `https://docs.example.org/config#proxies`,
  so they also work where the project's files aren't,
  e.g., on PyPI.
  Those that start with `/` are from the site's root.
- MkDocs admonitions, e.g., `!!! note`, become GitHub alerts.

The site is taken to be built from the folder the included file is in;
if it's in a subfolder, name the site's with `site-dir`,
e.g., `site-dir=docs`.

## Running

Assuming you named your stage `README.md`, as `calkit xr` does,
name the stage or one of the stages it declares:

```sh
calkit run README.md
calkit run README.md/analysis
```

A stage keyed by some other name is run by that name, like any other
stage kind.

Stages depend on the scripts extracted from their blocks
(written under `.calkit/markdown/`, which is Git-ignored),
not on the Markdown file itself,
so editing prose never invalidates anything, and editing a code block
invalidates only the stage that block belongs to.

In VS Code, the Calkit extension puts a "Run stage" action above each
annotated block, and lists the file's stages under it in the sidebar.

## Bootstrapping with `calkit xr`

`calkit xr README.md` turns a plain README into a pipeline:

1. Code blocks in Python, R, or Julia are annotated as stages,
   named for their language (`py`, `r`, `jl`) so consecutive blocks join
   into one script per language, and blocks that install packages are
   annotated as the environment those stages run in.
   Blocks that already carry an annotation are left alone, and shell
   blocks are never promoted to stages, since those are usually
   instructions for the reader.
2. Stages that still name no environment get one detected from their
   imports, written to `.calkit/envs/`, and recorded on the block.
3. The project is initialized if it isn't one yet, the `markdown` stage is
   added to `calkit.yaml`, and the stages are run.
   If one fails, everything `xr` changed is put back.

Use `--dry-run` to see what would be annotated and created without
changing anything.
Nothing is committed by `xr`: initialization leaves its files staged, so
a failed run can put everything back.

### Checking a README without making a Calkit project

`calkit xr README.md --no-record` runs the file's stages and then puts
the machinery back, so the project doesn't become a Calkit project:
`calkit.yaml`, `dvc.yaml`, and `.dvc` are restored, and the extracted
scripts and environments are removed. What the run _produced_ stays: the
annotated fences, injected output and values, whatever the stages wrote,
and the run log under `.calkit/local/logs/`. This is the mode for
testing that a README is runnable in a repository that has no interest
in a pipeline. Nothing is ever committed.

A run that fails---in either mode, interrupts included---cleans up the
same way, and additionally restores the Markdown file itself.

The cleanup restores what the run found, so run one calkit process in
the project at a time: another one running concurrently (a `calkit
status` poller, say) can write `dvc.yaml` in the window where the
pipeline briefly exists, and a file that was there when the run started
is preserved, not cleaned.

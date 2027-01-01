# The pipeline

The pipeline
defines and ties together the processes that produce
the project's important assets or artifacts, such as datasets,
figures, tables, and publications.
It is saved in the `pipeline` section of the `calkit.yaml` file,
and is compiled to a [DVC](https://dvc.org) pipeline (saved in `dvc.yaml`)
when `calkit run` is called.

A pipeline is composed of stages,
each of which has a specific type or "kind."
Each stage must specify the environment in which it runs to ensure it's
reproducible.
Calkit will automatically generate an "environment lock file"
at the start of a run
and can therefore automatically detect if an environment has changed,
and the affected stages need to be rerun.
Stages can also define `inputs` and `outputs`,
and you can decide how you'd like outputs to be stored, i.e., with Git or DVC.

Any stages that have not changed since they were last run will be skipped,
since their results will have been cached.

In the `calkit.yaml` file, you can define a `pipeline`
(and `environments`) like:

```yaml
# Define environments
environments:
  main:
    kind: uv-venv
    path: requirements.txt
    python: "3.13"
  texlive:
    kind: docker
    image: ghcr.io/calkit/latex:0.1.8

# Define the pipeline
pipeline:
  stages:
    collect-data:
      kind: python-script
      script_path: scripts/collect-data.py
      environment: main
      outputs:
        - data/raw.csv
        - path: data/meta.json
          storage: git
          delete_before_run: false
    process-data:
      kind: jupyter-notebook
      notebook_path: notebooks/process.ipynb
      environment: main
      inputs:
        - data/raw.csv
      outputs:
        - data/processed.csv
        - figures/fig1.png
    build-paper:
      kind: latex
      target_path: paper/paper.tex
      environment: texlive
      inputs:
        - figures/fig1.png
        - references.bib
```

## Inputs and outputs

Every stage can declare the paths it reads with `inputs`
and the paths it writes with `outputs`.
Together these are what let Calkit decide whether a stage is up-to-date:
a stage reruns when one of its inputs changes,
and its outputs are what get cached, stored, and handed to downstream stages.

Both accept either a plain path,
which is the common case,
or an object when you need to say more about it:

```yaml
outputs:
  - data/processed.csv # Plain path, stored with DVC
  - path: data/meta.json
    storage: git
    delete_before_run: false
```

### Where outputs are stored

An output's `storage` decides which system tracks it:

| Value     | Meaning                                                                                                                                                                                  |
| --------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `dvc`     | Track with DVC. The default, and the right choice for most data and figures.                                                                                                             |
| `git`     | Track with Git, for small text files worth reading in a diff.                                                                                                                            |
| `dvc-zip` | Zip the directory and track the archive with DVC, for directories of many small files. See [large folders of many small files](../version-control.md#large-folders-of-many-small-files). |
| null      | Leave the path untracked, i.e., produced but neither committed nor cached.                                                                                                               |

<!-- TODO: needs human review -->

Everything a stage writes into an output is part of it,
so an output stored in Git is committed whole,
even files a `.gitignore` rule would leave out,
e.g., logs matched by a general `*.log` rule.
Otherwise a fresh copy of the project would be missing them,
and the stage, and everything after it, would look out of date.
`calkit run` stages the outputs stored in Git of the stages it ran,
and it and `calkit add` say which ignored files they added.
Files larger than 50 MB aren't added to Git;
they're reported instead.

To leave files out of an output, so they're neither stored nor
counted as part of it, list them under `ignore`,
written like `.gitignore` patterns, relative to the output:

```yaml
outputs:
  - path: results
    storage: git
    ignore:
      - "*.log"
      - /scratch/
```

Changing `ignore` changes what counts as the output,
so its stage will run again,
and files Git already has that it now leaves out
are removed from Git, but kept on disk.

`calkit status` and `calkit check storage` list files in outputs
that are stored nowhere,
and `calkit fix storage` adds them.

By default an output is removed before the stage runs,
so each run starts from a clean slate
rather than building on the previous run's file.
Set `delete_before_run: false` for an output the stage appends to
or updates in place;
this maps to DVC's `persist`.

If the pipeline has been run and outputs are already tracked,
changing an output's storage location
can be done with `calkit update path-storage`.

### Depending on part of a file

<!-- TODO: needs human review -->

A stage that lists a file as an input reruns when anything in it changes,
even a comment.
When a stage only uses some of a file, e.g., a few settings or one function,
list that part instead:

```yaml
pipeline:
  stages:
    simulate:
      kind: python-script
      script_path: scripts/simulate.py
      environment: main
      iterate_over:
        - arg_name: case
          values: [baseline, yawed]
      inputs:
        - kind: file-part
          path: config.yaml
          key: [turbine.tilt, "cases.{case}"]
        - kind: python-object
          path: scripts/helpers.py
          name: load_config
        - kind: fragment
          path: scripts/constants.m
          name: rotor
      outputs:
        - results/{case}.csv
```

A `file-part` input with a `key` is part of a **YAML, JSON, or TOML** file:
the key's value, with nested keys joined by dots.
It's compared by what it means,
so comments, formatting, and the rest of the file can change without
rerunning the stage.
The order things are in counts,
since code can go through them in that order.
Leave out `key` to depend on all of the file,
still ignoring comments and formatting,
which works for a Python file too.

A `python-object` input is a function, class, or variable in a
**Python** file, named by `name`,
along with whatever it uses from the same file.
Comments, docstrings, and formatting don't count,
except docstrings other code could be reading,
i.e., all of them in a file that uses, e.g., `__doc__` or `inspect.getdoc`,
and those of decorated functions and classes based on others.
Anything that runs when the file is imported counts for every object in it,
since it could change what any of them does,
e.g., setting Matplotlib's `rcParams`, a decorated function,
a class based on another, or a variable set by calling a function.
A change to one of those reruns every stage that uses the file,
so this works best for files that mostly define plain functions
and constants.

A `fragment` input is lines marked in **any text file**,
with comments in the file's own language, each on a line of its own:

```matlab
% calkit fragment name=rotor
R = 63;
tilt = 6;
% /calkit fragment
```

They're compared as text, so any change to them, even to a comment,
reruns the stage.
The markers stay with the lines as the rest of the file changes.
Fragments can be nested, and names must be unique in a file.
In LaTeX, they can be marked with a
[`ckfragment` environment](../latex.md#including-part-of-another-document)
instead, and included in other documents.
A Markdown file's fragments can also be
[included in other Markdown files](markdown.md#including-text-from-other-files).

If a file can't be marked, e.g., because a program writes it,
a `file-part` input with `lines` is a range of its lines,
counting from 1, e.g., `12-40`, or a list of ranges.
They're compared as text, so any change to them reruns the stage.
Lines added or removed above them shift what the range covers,
so update `lines` when that happens.
Calkit warns when the lines a stage used before turn up somewhere else.

List everything the stage reads,
since a change to something that isn't listed won't rerun it.
Likewise, a Python object covers imports only as they're written,
so if it imports one of the project's own modules, list that too.
It also covers functions that set a variable it uses with `global`,
but not ones that change what's in it, e.g., add to a list.

The stage depends on all of the file if another stage makes it,
if two keys stages use from it only differ by case, e.g., `t` and `T`,
or if a value of an iterated stage used in the path or key has a character
that can't go in a file name as it is, e.g., a space.

### Depending on another stage's outputs

Instead of repeating paths, an input can name a stage
and pick up whatever that stage produces:

```yaml
inputs:
  - from_stage_outputs: collect-data
```

<!-- TODO: needs human review -->

That includes outputs the stage
[lists in files](#inputs-and-outputs-listed-in-files).
For an iterated stage, it's the outputs of every item.
To depend on one item's, name it as `calkit run` does:

```yaml
inputs:
  - from_stage_outputs: postprocess@Baseline
```

An iterated stage can name the item with its own values,
so each of its items depends only on the matching one:

```yaml
plot:
  kind: python-script
  script_path: scripts/plot.py
  args: ["{case}"]
  environment: py
  iterate_over:
    - arg_name: case
      values: [Baseline, Sensitivity]
  inputs:
    - from_stage_outputs: postprocess@{case}
  outputs:
    - figures/{case}.png
```

The full set of properties for each of these objects is listed under
[nested parameter types](#nested-parameter-types).

### Detecting inputs

<!-- TODO: needs human review -->

Instead of listing everything a script reads,
a stage can have Calkit detect it:

```yaml
pipeline:
  stages:
    collect-data:
      kind: matlab-script
      script_path: scripts/collect_data.m
      environment: matlab
      detect_inputs: true
```

Before the stage runs, Calkit finds the files it reads,
e.g., the functions a MATLAB script calls,
or the modules a Python script imports and the files it opens,
and the stage depends on them as if they were listed under `inputs`.
The project's own code is followed too,
e.g., the modules those modules import,
the scripts an R, Julia, or shell script sources or includes,
or the ones a shell command runs.

What it finds is written to `.calkit/detected-inputs/collect-data.json`,
which is kept in Git,
so `calkit status` can tell whether the stage is out of date
without detecting again.
`calkit run` detects again when the stage's script, command,
or environment changes,
or one of the files it found changes or is gone,
or one it couldn't find is added,
and after the stage fails,
since what fixes it may be a new file.
Calling a new function means editing a file that's already an input,
so the next `calkit run` finds it before running the stage.
`calkit status` shows detection as part of the stage,
not as a stage of its own.

Anything detection misses, e.g., a file whose name is built at run time,
can still be listed under `inputs`.
Files outside the project can't be inputs,
so detection warns about any the stage reads.
If the stage lists [part of a file](#depending-on-part-of-a-file)
that detection finds, it depends on that part rather than the whole file.
Since a change anywhere in the file could change what's detected,
`calkit status` shows the stage as out of date until the next `calkit run`,
which detects again but only reruns the stage if the part changed.

<!-- TODO: needs human review -->

`detect_inputs` can instead list files to detect from,
in place of what the stage runs,
which are then inputs too:

```yaml
detect_inputs:
  - src/postprocess.m
```

This helps when detecting from the stage's own script finds too much,
e.g., MATLAB counts every method of a class a script uses,
so a stage calling one method would depend on all of them.
Each file is detected from by its extension:
`.py`, `.m`, `.jl`, `.r`, `.sh`, or `.ipynb`.

<!-- TODO: needs human review -->

In an iterated stage, each item's inputs are detected on their own,
with its values filled in, e.g., `detect_inputs: ["src/@{model}/fit.m"]`,
and written to `.calkit/detected-inputs/<stage>/<item>.json`,
e.g., `.calkit/detected-inputs/fit/linear.json` for `fit@linear`,
so an item reruns only when something it reads changes.

### Inputs and outputs listed in files

<!-- TODO: needs human review -->

A stage can also take more of its inputs and outputs from files,
e.g., ones its own code writes,
with a `list-file` entry under `inputs` or `outputs`.
A JSON or YAML file holds a list,
each entry written as it would be in the stage,
and a `.txt` file holds a path per line:

```yaml
pipeline:
  stages:
    postprocess:
      kind: matlab-command
      command: obj={case}; obj.postprocess();
      environment: matlab
      iterate_over:
        - arg_name: case
          values: [Baseline, Sensitivity]
      inputs:
        - kind: list-file
          path: analysis/{case}/inputs.json
      outputs:
        - results/{case}/summary.json
        - kind: list-file
          path: analysis/{case}/outputs.json
```

Here `analysis/Baseline/outputs.json` could hold:

```json
[
  "figures/baseline_power.pdf",
  { "path": "tables/baseline.csv", "storage": "git" }
]
```

The listed paths are used as if they were written in the stage,
so listed outputs are stored like any other,
and other stages can take them as inputs.
The files holding the lists are inputs of the stage too,
so changing a list runs it again.
Each file must exist, unless another stage makes it.

This is how an iterated stage's items get inputs and outputs of their own,
which they otherwise share:
naming a file with the item's values, as above,
gives each item its own list,
so an item reruns only when one of its own inputs changes.
Other stages can depend on the outputs of every item,
or of one, as in
[depending on another stage's outputs](#depending-on-another-stages-outputs).

<!-- TODO: needs human review -->

## Renaming a stage

To rename a stage, use `calkit rename stage`, or `calkit mv stage` for
short, e.g.:

```sh
calkit rename stage collect-data collect
```

This updates what refers to it in `calkit.yaml`,
e.g., inputs with `from_stage_outputs`,
and the figures, datasets, and publications it makes.
Its runs are renamed in `dvc.lock` and `.calkit/stage-runs.json`,
and the files Calkit keeps for it are moved,
e.g., its logs from a job scheduler,
so it doesn't run again.
The changes are committed, unless `--no-commit` is passed,
and `--dry-run` shows what would change without changing anything.

## Stage types and unique attributes

All stage declarations require a `kind` and an `environment`,
and can specify `inputs` and `outputs`.
The different kinds of stages and their unique attributes are listed below.
For more details, see `calkit.models.pipeline`.

<!-- TODO: needs human review -->

### `python-script`

- `script_path`
- `args` (list, optional)
- `environment` (optional; without it, the script runs in the environment
  it [declares itself](../environments.md#scripts-that-declare-their-own))

### `shell-command`

- `command`
- `shell` (optional, e.g., `bash`, `sh`, `zsh`; default: `bash`)

### `shell-script`

- `script_path`
- `shell` (optional, e.g., `bash`, `sh`, `zsh`; default: `bash`)
- `args` (list, optional)

### `matlab-script`

- `script_path`

### `latex`

- `target_path`

### `docker-command`

- `command`

### `r-script`

- `script_path`
- `args` (list, optional)

### `julia-script`

- `script_path`
- `args`

### `julia-command`

- `command`

<!-- TODO: needs human review -->

### `mermaid-export`

- `source_path`, e.g., `figures/setup.mmd`
- `outputs`, one PDF, SVG, or PNG
- `config_path` (optional, a Mermaid configuration JSON, e.g., for its theme)

Draws a [Mermaid](https://mermaid.js.org) diagram, e.g., a PDF to include
in a paper.
The Mermaid CLI comes from the stage's `environment`,
an [npm or Bun environment](../environments.md#javascript-npm-and-bun)
with `@mermaid-js/mermaid-cli`,
so its version is locked with the project and no Docker is needed.
Add one with, e.g.:

```sh
calkit new mermaid-stage -n setup-diagram \
  --source figures/setup.mmd -o figures/setup.pdf
```

which creates an npm environment named `mermaid` for it,
unless one by that name exists.

<!-- TODO: needs human review -->

To draw in a paper's font, set it in the diagram, e.g., in its frontmatter,
or in the stage's `config_path`:

```yaml
# figures/setup.mmd
---
config:
  themeVariables:
    fontFamily: '"Charis SIL", serif'
---
```

The stage then needs that font installed,
so where it isn't, the stage is skipped,
rather than drawing the diagram in another font.
To have Calkit install it, e.g., on CI,
give the project a [font requirement](../requirements.md#fonts)
with the same name and the font's files:

```yaml
# calkit.yaml
requirements:
  - kind: font
    name: Charis SIL
    path: fonts/CharisSIL-*.ttf
```

Use the font's family name, as a font viewer shows it,
e.g., `Charis SIL` rather than `CharisSIL`.

### `markdown`

- `target_path`

A stage sourced from a Markdown file's annotated code blocks;
see [Runnable Markdown](markdown.md).

## Iteration

### Over a list of values

```yaml
pipeline:
  stages:
    my-iter-stage:
      kind: python-script
      script_path: scripts/my-script.py
      args:
        - "--model={var}"
      iterate_over:
        - arg_name: var
          values:
            - some-model
            - some-other-model
      inputs:
        - data/raw
      outputs:
        - models/{var}.h5
```

### Over a table (or list of lists)

```yaml
pipeline:
  stages:
    my-iter-stage:
      kind: python-script
      script_path: scripts/my-script.py
      args:
        - "--model={var1}"
        - "--n_estimators={var2}"
      iterate_over:
        - arg_name: [var1, var2]
          values:
            - [some-model, 5]
            - [some-other-model, 7]
      inputs:
        - data/raw
      outputs:
        - models/{var1}-{var2}.h5
```

### Over rows of named values

<!-- TODO: needs human review -->

Values can also be rows of named values,
e.g., to pass a site's location along with its name.
A stage refers to a row's first value by the arg name alone,
e.g., `{site}`, which also names the item,
and to the others by name, e.g., `{site.lat}`.
Each row needs the same names, starting with the same one,
other than `kind` or `parameter`, which mark ranges and parameters.

```yaml
pipeline:
  stages:
    my-iter-stage:
      kind: python-script
      script_path: scripts/my-script.py
      args:
        - "--site={site}"
        - "--lat={site.lat}"
        - "--lon={site.lon}"
      iterate_over:
        - arg_name: site
          values:
            - { name: site-a, lat: 40.1, lon: -105.2 }
            - { name: site-b, lat: 35.0, lon: -90.0 }
      outputs:
        - results/{site}.csv
```

Rows can also be kept in a project parameter,
so stages can share them:

```yaml
parameters:
  sites:
    - { name: site-a, lat: 40.1, lon: -105.2 }
    - { name: site-b, lat: 35.0, lon: -90.0 }
pipeline:
  stages:
    my-iter-stage:
      # ...
      iterate_over:
        - arg_name: site
          values:
            - parameter: sites
```

### Over ranges of numbers

```yaml
pipeline:
  stages:
    my-iter-stage:
      kind: python-script
      script_path: scripts/my-script.py
      args:
        - "--thresh={thresh}"
      iterate_over:
        - arg_name: thresh
          values:
            - kind: range
              start: 0
              stop: 20
              step: 0.5
            - kind: range
              start: 30
              stop: 35
            - 41
      inputs:
        - data/raw
      outputs:
        - results/{thresh}.csv
```

### Over date ranges

<!-- TODO: needs human review -->

A `date-range` iterates over periods of time,
e.g., to fetch a source's data one month at a time.
Each item is named as its period starts,
e.g., `2026-11-10` for a day, `2026-W46` for a week,
`2026-11-15` for a half-month, `2026-11` for a month,
`2026Q4` for a quarter, or `2026` for a year.

```yaml
pipeline:
  stages:
    fetch:
      kind: python-script
      script_path: scripts/fetch.py
      args:
        - "--quarter={quarter}"
      iterate_over:
        - arg_name: quarter
          values:
            - kind: date-range
              start: 2024-03-22
              step: 1 quarter
              state_storage: git
      outputs:
        - data/raw/{quarter}
```

`start` is a day, e.g., `2024-03-22`, or a period, e.g., `2024-03` or
`2024Q1`, and the first item is the period containing it.
`stop`, which isn't included, defaults to `today`,
so an item is added once a new period has a full day,
and the range keeps growing without editing `calkit.yaml`.
Until a range has a full day, its stage has no items,
so it's left out of the pipeline.
Multiples of a step, e.g., `2 months`, are counted from 1970,
and days start in `timezone`, which defaults to UTC.

<!-- TODO: needs human review -->

A `half-month` step's periods start on the 1st and 15th of each month.
With two arg names, a date range's items are its periods' windows instead,
as their start and end, which isn't included,
e.g., for a script that takes a window rather than a period:

```yaml
iterate_over:
  - arg_name: [start, end]
    values:
      - kind: date-range
        start: 2024-12-01
        stop: 2025-02-01
        step: half-month
```

This runs it from `2024-12-01` to `2024-12-15`,
from `2024-12-15` to `2025-01-01`, and so on,
with each item named for both, e.g., `stage@2024-12-15-2025-01-01`.

With `state_storage`, each item depends on a directory for its period,
`.calkit/date-ranges/<stage>/<period>`
(or `.calkit/local/date-ranges/<stage>/<period>` for `local`),
in which Calkit keeps `period.json`:

```json
{
  "period": "2026Q4",
  "start": "2026-10-01",
  "end": "2027-01-01",
  "through": "2026-11-09"
}
```

`start` and `end` are the period's window within the range,
`end` not included,
and `through` is its last day that is over.
`through` moves each day while a period is open,
so only its item goes out of date,
once a day and once more when the period closes.
A stage can read `through` to stop there,
so what it gets for a day doesn't depend on when it runs.

Anything else written in a period's directory is part of what its item
depends on, so a stage that fingerprints a source for each period,
e.g., listing the files it holds, reruns just the items whose source
changed, e.g., when an old period is backfilled:

```yaml
list-source:
  kind: python-script
  script_path: scripts/list.py
  args:
    - "--quarter={quarter}"
  always_run: true
  iterate_over:
    - arg_name: quarter
      values:
        - kind: date-range
          start: 2024-03-22
          step: 1 quarter
  outputs:
    - path: .calkit/date-ranges/fetch/{quarter}/listing.json
      storage: git
```

A fingerprint should describe only the data,
since anything else in it, e.g., when it was taken,
would put every item out of date each time.
Kept in Git, the fingerprints' history is a record of how the source
changed.

### Leaving items out

<!-- TODO: needs human review -->

An iteration's `exclude` lists items to leave out,
e.g., one whose data is missing.
Each is the values an item has, by arg name,
which can come from any of the stage's iterations,
and an item with all of them is left out:

```yaml
iterate_over:
  - arg_name: site
    values: [COLSTRIP, Laramie_River]
  - arg_name: [start, end]
    values:
      - kind: date-range
        start: 2024-12-01
        stop: 2026-08-01
        step: half-month
    exclude:
      - site: Laramie_River
        start: 2025-03-15
```

For an iteration with a single arg name,
an exclusion can be just a value, e.g., `exclude: [3]`.

### Over date ranges for each item

<!-- TODO: needs human review -->

A date range's `start` and `stop` can use an earlier iteration's values,
so each item gets its own range,
e.g., for sites whose data spans different dates.
This stage runs a script for each site's half-month windows,
from December 2024 until each site's `stop`,
except for one window whose data is missing:

```yaml
pipeline:
  stages:
    average-rotated:
      kind: python-script
      script_path: run_avgs.py
      args:
        - --sites
        - "{site}"
        - --window
        - "{start}"
        - "{end}"
      iterate_over:
        - arg_name: site
          values:
            - { name: NEW_MADRID, stop: 2026-08-01 }
            - { name: INTERMOUNTAIN, stop: 2026-08-01 }
            - { name: Laramie_River, stop: 2026-08-01 }
            - { name: COLSTRIP, stop: 2026-08-01 }
            - { name: FORT_MARTIN, stop: 2026-08-01 }
            - { name: LABADIE, stop: 2026-08-01 }
            - { name: SCHERER, stop: 2026-08-01 }
            - { name: XAI_PP, stop: 2026-08-15 }
        - arg_name: [start, end]
          values:
            - kind: date-range
              start: 2024-12-01
              stop: "{site.stop}"
              step: half-month
          exclude:
            - site: Laramie_River
              start: 2025-03-15
      outputs:
        - tempo_output/{site}_{start}_{end}_windrotated.nc
```

Its 320 items are the same as listing each as `[site, start, end]`,
with the same names, e.g., `average-rotated@XAI_PP-2026-08-01-2026-08-15`,
so a stage can be rewritten this way without rerunning them.

### In different environments

<!-- TODO: needs human review -->

A stage's `environment` can use its values too,
e.g., to run the same script with two versions of a package,
each in its own environment:

```yaml
pipeline:
  stages:
    fit:
      kind: python-script
      script_path: scripts/fit.py
      environment: "{env}"
      args:
        - "--out=results/{env}.csv"
      iterate_over:
        - arg_name: env
          values: [py-old, py-new]
      outputs:
        - results/{env}.csv
```

Quote it, since YAML reads `{env}` alone as a mapping.
Each value has to be a runtime environment, e.g., `uv-venv` or `conda`,
rather than a machine or a `switch`,
though it can run inside one, e.g., `cluster:{env}`.
Each item is rerun when its own environment changes,
as long as the environment's lock files are named after it,
as they usually are; otherwise, it's rerun when any of them do.

## Automatic stage and environment detection

The `calkit xr` command, which stands for "execute and record,"
can be used to automatically generate pipeline stages and environments from
scripts (Python, MATLAB, Julia, R, and shell),
notebooks, LaTeX source files, or shell commands.

For example, if you have a Python script in `scripts/run.py`, you can
call:

```sh
calkit xr scripts/run.py
```

Calkit will attempt to detect which environment in which this script should run,
creating one if necessary (it can also be specified with the `-e` flag.)
Calkit will then try to detect inputs and outputs
and attempt to run the stage it created.
If successful, it will be added to the pipeline and kept reproducible from
that point onwards.
That is, calling `calkit run` again will detect if the script, environment,
or any input files have changed, and rerun if so.

### What commands work best with `xr`

`xr` works best when your command has a clear executable and arguments,
or when the first argument is a recognized file type (for example `.py`,
`.ipynb`, `.tex`, `.jl`, `.R`, `.m`, `.sh`).

For Docker commands:

- `docker run` commands are supported.
- For some CLI-style images (for example Mermaid CLI), Calkit converts the
  command into a `command` stage and configures Docker `entrypoint` mode.
- For other images, Calkit keeps a `shell-command` stage, infers a Docker
  environment from the image, and stores the inner command (the command run
  inside the container) as the stage command.

### What I/O `xr` can usually detect

I/O detection is heuristic and depends on stage kind.
It is strongest for:

- Python/R/Julia scripts with common file read/write APIs.
- Notebooks with straightforward file reads/writes.
- LaTeX includes and bibliography references.
- Shell commands that use redirection (`<`, `>`, `>>`) and common
  file operations (for example `cp` and `mv`).

For Docker shell commands, I/O detection is applied to the inner command
inside `docker run`, not the outer Docker wrapper.

I/O detection is less reliable when paths are dynamic (constructed at runtime,
read from environment variables, generated in loops, or hidden behind custom
wrappers).

When needed, provide explicit paths with:

- `--input` (repeatable)
- `--output` (repeatable)
- `--no-detect-io` to disable automatic detection completely

### How environment detection works

At a high level, `xr` chooses environments in this order:

1. Use `--environment` if provided.
2. Reuse an existing matching stage environment when possible.
3. Infer from stage language and dependencies:
   - Python: typically `pyproject.toml`, `requirements.txt`, `environment.yml`,
     or a generated Python environment spec.
   - R: typically `DESCRIPTION` or a generated `renv` spec.
   - Julia: typically `Project.toml` or a generated Julia project spec.
   - LaTeX: typically a TeX Live environment.
4. For shell commands:
   - `docker run ...` can infer a Docker environment from the image.
   - non-Docker shell commands default to `_system` unless explicitly set.

If you want to inspect what `xr` would do without changing project files,
use the `--dry-run` option.

<!-- AUTO-GENERATED: PIPELINE-STAGE-KINDS:START -->

## Pipeline stage kind reference

Stage definitions belong in `pipeline.stages` in `calkit.yaml`.

Common stage parameters:

| Parameter           | Type                                                                                                                                                                                                          | Required | Default   | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------- | --------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `environment`       | str                                                                                                                                                                                                           | yes      |           | Name of the environment in which to run this stage.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `wdir`              | str \| None                                                                                                                                                                                                   | no       | null      | Working directory in which to run, relative to the project root. Note that all other paths in the stage are relative to this.                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `inputs`            | list[str \| EnvVarInput \| ScheduleInput \| FilePartInput \| PythonObjectInput \| FragmentInput \| ListFile \| PathInput \| InputsFromStageOutputs]                                                           | no       |           | Paths this stage depends on, which trigger a rerun when they change. Normally plain path strings; an object carrying a 'path' is also accepted, an 'env-var' entry makes the stage depend on an environment variable's value, a 'schedule' entry makes it run once per period, e.g., once a day, a 'file-part' entry makes it depend on part of a file, a 'python-object' entry on a function, class, or variable in a Python file, a 'fragment' entry on lines marked in a text file, and a 'list-file' entry names a file listing more of them. |
| `outputs`           | list[str \| PathOutput \| ListFile]                                                                                                                                                                           | no       |           | Paths this stage produces. A 'list-file' entry names a file listing more of them.                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `always_run`        | bool                                                                                                                                                                                                          | no       | False     | Run this stage every time the pipeline is run, even if nothing has changed.                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `iterate_over`      | list[StageIteration] \| None                                                                                                                                                                                  | no       | null      | Arguments over which to run this stage multiple times.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `description`       | str \| None                                                                                                                                                                                                   | no       | null      | A description of what this stage does.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `frozen`            | bool                                                                                                                                                                                                          | no       | False     | Never rerun this stage, treating its outputs as up-to-date, unless it's named outright with 'calkit run --force'.                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `scheduler`         | StageSchedulerOptions \| None                                                                                                                                                                                 | no       | null      | Options for running this stage on a job scheduler (SLURM or PBS).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `setup`             | list[str] \| None                                                                                                                                                                                             | no       | null      | Commands run before this stage's own command, in the same shell as the command, so a variable they set or a function they define is in scope for it, exported or not. Combined with the environment's 'default_setup' as 'env_default_setup' says. Only for environments that have one: 'system', 'slurm', and 'pbs'.                                                                                                                                                                                                                             |
| `env_default_setup` | Literal['ignore', 'replace', 'merge']                                                                                                                                                                         | no       | 'replace' | How to combine 'setup' with the environment's 'default_setup'. 'replace' (default) runs the environment's only when the stage names none of its own; 'merge' runs the environment's first, then the stage's; 'ignore' never runs the environment's.                                                                                                                                                                                                                                                                                               |
| `requirements`      | list[str \| SystemNumberRequirement \| SystemValueRequirement \| SetupRequirement \| FontRequirement \| AwsCredentialsRequirement \| MatlabRequirement \| Requirement \| dict[str, RequirementAttrs \| None]] | no       |           | What must be true where this stage runs, in addition to its environments' requirements. On a machine where they aren't met, the stage is skipped and keeps its outputs.                                                                                                                                                                                                                                                                                                                                                                           |
| `slurm`             | StageSchedulerOptions \| None                                                                                                                                                                                 | no       | null      | Deprecated name for 'scheduler'; set 'scheduler' instead.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |

Parameters whose type is a named object, like `PathOutput`, are described under [nested parameter types](#nested-parameter-types).

### `command`

Model class: `CommandStage`

| Kind-specific parameter | Type | Required | Default | Description                        |
| ----------------------- | ---- | -------- | ------- | ---------------------------------- |
| `command`               | str  | yes      |         | Command to run in the environment. |

### `docker-command`

Model class: `DockerCommandStage`

| Kind-specific parameter | Type | Required | Default | Description                                           |
| ----------------------- | ---- | -------- | ------- | ----------------------------------------------------- |
| `command`               | str  | yes      |         | Full command to run, including the 'docker run' call. |

### `gimp-export`

Model class: `GimpExportStage`

A figure GIMP exports, flattened, from an XCF file, e.g., a PNG.

GIMP runs from the system, unless the stage is in an environment with
it, e.g., a Docker one, which it then runs in.

| Kind-specific parameter | Type                    | Required | Default    | Description                                                                      |
| ----------------------- | ----------------------- | -------- | ---------- | -------------------------------------------------------------------------------- |
| `environment`           | str                     | no       | '\_system' | Name of the environment in which to run this stage.                              |
| `outputs`               | list[str \| PathOutput] | yes      |            | The file to export, whose extension says what format, e.g., 'figures/setup.png'. |
| `source_path`           | str                     | yes      |            | The XCF file to export from.                                                     |

### `google-docs-export`

Model class: `GoogleDocsExportStage`

A Google Docs document exported to the project, e.g., as a PDF,
Word, or Markdown file.

| Kind-specific parameter | Type                    | Required | Default    | Description                                              |
| ----------------------- | ----------------------- | -------- | ---------- | -------------------------------------------------------- |
| `environment`           | str                     | no       | '\_system' | Name of the environment in which to run this stage.      |
| `outputs`               | list[str \| PathOutput] | yes      |            | Files to export it to, by extension, e.g., a PDF.        |
| `url`                   | str                     | yes      |            | URL of the document.                                     |
| `comments`              | bool                    | no       | False      | Whether to keep the document's comments in its Markdown. |

### `google-drawings-export`

Model class: `GoogleDrawingsExportStage`

A Google Drawings file exported to the project as a figure, e.g., a
PNG, SVG, or PDF.

| Kind-specific parameter | Type                    | Required | Default    | Description                                         |
| ----------------------- | ----------------------- | -------- | ---------- | --------------------------------------------------- |
| `environment`           | str                     | no       | '\_system' | Name of the environment in which to run this stage. |
| `outputs`               | list[str \| PathOutput] | yes      |            | Files to export it to, by extension, e.g., a PDF.   |
| `url`                   | str                     | yes      |            | URL of the drawing.                                 |

### `google-sheets-export`

Model class: `GoogleSheetsExportStage`

A Google Sheets spreadsheet exported to the project, e.g., as an
Excel file, or its first sheet as a CSV.

| Kind-specific parameter | Type                    | Required | Default    | Description                                         |
| ----------------------- | ----------------------- | -------- | ---------- | --------------------------------------------------- |
| `environment`           | str                     | no       | '\_system' | Name of the environment in which to run this stage. |
| `outputs`               | list[str \| PathOutput] | yes      |            | Files to export it to, by extension, e.g., a PDF.   |
| `url`                   | str                     | yes      |            | URL of the spreadsheet.                             |

### `google-slides-export`

Model class: `GoogleSlidesExportStage`

A Google Slides presentation exported to the project, e.g., as a PDF
or PowerPoint file, or one slide of it as a figure, a PDF or PNG cropped
to what's drawn on it.

Its images among its inputs, i.e., PNG, JPEG, or GIF figures, are put
in first: each replaces the images whose alt text title links to it,
e.g., 'calkit:figures/rates.png?kind=figure', keeping their place and
size, or, if there are none, is added to the first slide with that
title.

Its text boxes and tables can show values and tables from its inputs
too, linked the same way: a text box whose alt text title is, e.g.,
'calkit:results/wake.json?kind=value&key=mean_deficit&format=.2f'
shows that value, with the settings of the 'ckvalue' shortcode, and a
table whose alt text title is, e.g.,
'calkit:results/cases.csv?kind=table' shows that CSV's cells.

| Kind-specific parameter | Type                           | Required | Default    | Description                                                                                                                               |
| ----------------------- | ------------------------------ | -------- | ---------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `environment`           | str                            | no       | '\_system' | Name of the environment in which to run this stage.                                                                                       |
| `outputs`               | list[str \| GoogleSlideOutput] | yes      |            | Files to export it to, by extension, e.g., a PDF, or a figure made from one slide, e.g., {path: figures/setup.pdf, slide: g2c3a1b9_0_12}. |
| `url`                   | str                            | yes      |            | URL of the presentation.                                                                                                                  |

### `inkscape-export`

Model class: `InkscapeExportStage`

A figure Inkscape exports from an SVG, e.g., a PNG or PDF.

Inkscape runs from the system, unless the stage is in an environment
with it, e.g., a Docker one, which it then runs in.

| Kind-specific parameter | Type                    | Required | Default    | Description                                                                      |
| ----------------------- | ----------------------- | -------- | ---------- | -------------------------------------------------------------------------------- |
| `environment`           | str                     | no       | '\_system' | Name of the environment in which to run this stage.                              |
| `outputs`               | list[str \| PathOutput] | yes      |            | The file to export, whose extension says what format, e.g., 'figures/setup.png'. |
| `source_path`           | str                     | yes      |            | The SVG to export from.                                                          |
| `dpi`                   | int \| None             | no       | null       | Resolution of an exported PNG.                                                   |

### `json-to-latex`

Model class: `JsonToLatexStage`

| Kind-specific parameter | Type                    | Required | Default    | Description                                                                                                                                                                                                                                           |
| ----------------------- | ----------------------- | -------- | ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `environment`           | str                     | no       | '\_system' | Name of the environment in which to run this stage.                                                                                                                                                                                                   |
| `outputs`               | list[str \| PathOutput] | no       |            | Paths this stage produces.                                                                                                                                                                                                                            |
| `command_name`          | str \| None             | no       | null       | Name of the LaTeX command to define for each value.                                                                                                                                                                                                   |
| `format`                | dict[str, str] \| None  | no       | null       | Format strings for values, keyed by their JSON key.                                                                                                                                                                                                   |
| `keys`                  | list[str]               | no       |            | Keys to expose to the document, dotted to reach into nested output, e.g., 'cases.a.cp'. Without any, every top-level key is exposed, which is fine for a results file written for the paper and unwieldy for one exported wholesale from an analysis. |

### `julia-command`

Model class: `JuliaCommandStage`

| Kind-specific parameter | Type | Required | Default | Description           |
| ----------------------- | ---- | -------- | ------- | --------------------- |
| `command`               | str  | yes      |         | Julia command to run. |

### `julia-script`

Model class: `JuliaScriptStage`

| Kind-specific parameter | Type              | Required | Default | Description                                                                                                                                                                                                                      |
| ----------------------- | ----------------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `script_path`           | str               | yes      |         | Path to the Julia script to run.                                                                                                                                                                                                 |
| `detect_inputs`         | bool \| list[str] | no       | False   | Detect the files the script reads, e.g., files it includes, before it runs, so they needn't be listed in 'inputs'. A list of files detects from them instead. Detection reruns when the script or what it last detected changes. |
| `args`                  | list[str]         | no       |         | Arguments passed to the script, each item one argument.                                                                                                                                                                          |

### `jupyter-notebook`

Model class: `JupyterNotebookStage`

A stage that runs a Jupyter notebook.

Notebooks need to be cleaned of outputs so they can be used as DVC
dependencies. The `status` and `run` commands handle this
automatically.

| Kind-specific parameter  | Type                                         | Required | Default | Description                                                                                                                                                                                                                                 |
| ------------------------ | -------------------------------------------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `notebook_path`          | str                                          | yes      |         | Path to the notebook to execute.                                                                                                                                                                                                            |
| `detect_inputs`          | bool \| list[str]                            | no       | False   | Detect the files the notebook reads, e.g., local modules it imports, before it runs, so they needn't be listed in 'inputs'. A list of files detects from them instead. Detection reruns when the notebook or what it last detected changes. |
| `cleaned_ipynb_storage`  | Literal['git', 'dvc'] \| None                | no       | null    | Where to store the output-stripped notebook.                                                                                                                                                                                                |
| `executed_ipynb_storage` | Literal['git', 'dvc'] \| None                | no       | 'dvc'   | Where to store the executed notebook.                                                                                                                                                                                                       |
| `html_storage`           | Literal['git', 'dvc'] \| None                | no       | 'dvc'   | Where to store the executed notebook as HTML.                                                                                                                                                                                               |
| `parameters`             | dict[str, Any]                               | no       |         | Parameters injected into the notebook. A value like '{name}' is filled in from the project-level parameters.                                                                                                                                |
| `language`               | Literal['python', 'matlab', 'julia'] \| None | no       | null    | The notebook's language. Detected automatically if unset.                                                                                                                                                                                   |
| `cell_outputs`           | list[NotebookCellOutput]                     | no       |         | Values, figures, and tables the notebook's cells make, saved by Calkit when the notebook runs, so it doesn't have to write them. Only for Python notebooks.                                                                                 |

### `latex`

Model class: `LatexStage`

| Kind-specific parameter | Type                           | Required | Default | Description                                                                                                                                                                   |
| ----------------------- | ------------------------------ | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `target_path`           | str                            | yes      |         | Path to the .tex file to compile.                                                                                                                                             |
| `output_dir`            | str \| None                    | no       | null    | Directory for latexmk output. Defaults to compiling in place, alongside the target.                                                                                           |
| `aux_dir`               | str \| None                    | no       | null    | Directory for latexmk auxiliary files.                                                                                                                                        |
| `latexmkrc_path`        | str \| None                    | no       | null    | Path to a latexmkrc file to use.                                                                                                                                              |
| `pdf_storage`           | Literal['git', 'dvc'] \| None  | no       | 'dvc'   | Where to store the resulting PDF.                                                                                                                                             |
| `diffs`                 | list[str \| list[str]]         | no       |         | Comparisons to keep for this document, each a pair of revisions. A bare string compares that revision against the working tree, like the document itself is built from.       |
| `diff_pdf_storage`      | Literal['git', 'dvc'] \| None  | no       | 'dvc'   | Where to store the resulting diff PDFs.                                                                                                                                       |
| `keep_diff_tex`         | bool                           | no       | False   | Keep the old, new, and marked-up .tex files beside each diff PDF for inspection.                                                                                              |
| `verbose`               | bool                           | no       | False   | Show full latexmk output.                                                                                                                                                     |
| `force`                 | bool                           | no       | False   | Keep compiling despite errors (latexmk -f).                                                                                                                                   |
| `synctex`               | bool                           | no       | True    | Generate SyncTeX data for editor/PDF navigation.                                                                                                                              |
| `latexmk_args`          | list[str]                      | no       |         | Extra arguments passed straight through to latexmk, for control Calkit does not model.                                                                                        |
| `latexdiff_args`        | list[str]                      | no       |         | Extra arguments passed straight through to latexdiff when building diffs, e.g., '--type=CFONT'. Changed figures are shown old and new unless '--graphics-markup' is set here. |
| `diff_filter`           | PythonScriptDiffFilter \| None | no       | null    | Script each marked-up document is piped through before it's built, e.g., to drop changes that don't change the rendered text.                                                 |

### `manual-step`

Model class: `ManualStepStage`

A step someone does manually, e.g., exporting a figure from
Photoshop, which the pipeline asks for when its inputs change, e.g.,
the Photoshop file.

Its outputs are kept while it runs, since they're what the person
replaces, and the step checks that they changed.

| Kind-specific parameter | Type                    | Required | Default    | Description                                                        |
| ----------------------- | ----------------------- | -------- | ---------- | ------------------------------------------------------------------ |
| `environment`           | str                     | no       | '\_system' | Name of the environment in which to run this stage.                |
| `outputs`               | list[str \| PathOutput] | no       |            | Paths this stage produces.                                         |
| `message`               | str                     | yes      |            | What to do, e.g., 'In Photoshop, export figures/wake-diagram.png'. |
| `open`                  | ManualStepOpen \| None  | no       | null       | App to open for the step, and the file to open in it.              |

### `map-paths`

Model class: `MapPathsStage`

| Kind-specific parameter | Type                                                                      | Required | Default    | Description                                         |
| ----------------------- | ------------------------------------------------------------------------- | -------- | ---------- | --------------------------------------------------- |
| `environment`           | str                                                                       | no       | '\_system' | Name of the environment in which to run this stage. |
| `paths`                 | list[CopyFileToFile \| CopyFileToDir \| DirToDirMerge \| DirToDirReplace] | yes      |            | Copy operations to perform.                         |

### `marimo-html-wasm`

Model class: `MarimoHtmlWasmStage`

A stage that exports a marimo notebook to a WebAssembly app.

The app runs entirely in the browser via Pyodide, so it can be served
as static files with no backend.

marimo's export commands differ enough from each other that each gets
its own stage kind and CLI command, rather than one kind with a format
option whose other fields only apply to some of its values.

marimo's own export is not self-contained: it requires the data an app
reads to already sit in a `public` directory next to the notebook, and
copies only that directory into the output. Assembling that is this
stage's main job, and it happens in a build directory rather than
in place, so nothing is generated in the project tree. Paths in `include_paths` are
copied beneath `public` at their project-relative paths, so notebook
code that reads `mo.notebook_location() / "public" / "data.csv"` works
the same locally as it does in the browser.

`include_paths` is deliberately separate from `inputs` because these
files are published to the web, which should be opt-in per path rather
than inferred from the dependency graph. They are dependencies too.

| Kind-specific parameter | Type                          | Required | Default | Description                                                                                                  |
| ----------------------- | ----------------------------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------ |
| `notebook_path`         | str                           | yes      |         | Path to the marimo notebook to export.                                                                       |
| `layout_path`           | str \| None                   | no       | null    | Path to the notebook's layout file, if it has one.                                                           |
| `mode`                  | Literal['run', 'edit']        | no       | 'run'   | Whether the app runs its cells or opens as an editable notebook.                                             |
| `show_code`             | bool                          | no       | False   | Show the notebook's code in the app.                                                                         |
| `include_paths`         | list[str]                     | no       |         | Paths published with the app, readable from the notebook at 'public/<path>'. These are dependencies as well. |
| `output_dir`            | str                           | yes      |         | Directory into which the app is exported.                                                                    |
| `output_storage`        | Literal['git', 'dvc'] \| None | no       | 'dvc'   | Where to store the exported app.                                                                             |
| `validate_notebook`     | bool                          | no       | True    | Run the notebook before exporting, to catch one that would fail in the browser.                              |

### `markdown`

Model class: `MarkdownStage`

A stage sourced from a Markdown file's annotated code blocks.

This stands in for however many stages the file declares. It is
replaced by them at compile time (see
`calkit.markdown.expand_ck_info`), so nothing downstream needs to
know Markdown was involved.

`inputs`, `always_run`, `frozen`, and `scheduler` apply to
every stage the file's code blocks declare, and `always_run` and
`frozen` to its images' exports too. A file can't iterate or declare
outputs as a whole, since those belong to the individual stages in
it, and its stages always run in the project root, where the scripts
extracted from it are written.

| Kind-specific parameter | Type                | Required | Default    | Description                                                                                               |
| ----------------------- | ------------------- | -------- | ---------- | --------------------------------------------------------------------------------------------------------- |
| `environment`           | str                 | no       | '\_system' | Environment used by blocks that don't name one.                                                           |
| `wdir`                  | None                | no       | null       | Not supported; a Markdown file's stages run in the project root.                                          |
| `outputs`               | None                | no       | null       | Not supported; declare outputs on the file's blocks.                                                      |
| `iterate_over`          | None                | no       | null       | Not supported; markdown stages can't iterate.                                                             |
| `target_path`           | str                 | yes      |            | Path to the Markdown file.                                                                                |
| `pdf`                   | MarkdownPdf \| None | no       | null       | Also build the file into a PDF with pandoc and LaTeX. A file that only builds a PDF needs no code blocks. |

### `matlab-command`

Model class: `MatlabCommandStage`

| Kind-specific parameter | Type                                  | Required | Default | Description                                                                                                                                                                                                                                          |
| ----------------------- | ------------------------------------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `detect_inputs`         | bool \| list[str]                     | no       | False   | Detect the files the code reads, e.g., functions it calls, before it runs, so they needn't be listed in 'inputs'. A list of files detects from them instead. Detection reruns when the code or what it last detected changes.                        |
| `matlab_path`           | str \| list[str] \| None              | no       | null    | Folders to put on the MATLAB path, relative to the stage's wdir, each with its subfolders, the first listed winning, in addition to its environment's, as 'env_add_path' says.                                                                       |
| `env_add_path`          | Literal['ignore', 'replace', 'merge'] | no       | 'merge' | How to combine 'matlab_path' with the environment's 'add_path'. 'merge' (default) puts the stage's first, then the environment's; 'replace' uses the environment's only when the stage names none of its own; 'ignore' never uses the environment's. |
| `command`               | str                                   | yes      |         | MATLAB command to run.                                                                                                                                                                                                                               |

### `matlab-script`

Model class: `MatlabScriptStage`

| Kind-specific parameter | Type                                  | Required | Default | Description                                                                                                                                                                                                                                          |
| ----------------------- | ------------------------------------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `detect_inputs`         | bool \| list[str]                     | no       | False   | Detect the files the code reads, e.g., functions it calls, before it runs, so they needn't be listed in 'inputs'. A list of files detects from them instead. Detection reruns when the code or what it last detected changes.                        |
| `matlab_path`           | str \| list[str] \| None              | no       | null    | Folders to put on the MATLAB path, relative to the stage's wdir, each with its subfolders, the first listed winning, in addition to its environment's, as 'env_add_path' says.                                                                       |
| `env_add_path`          | Literal['ignore', 'replace', 'merge'] | no       | 'merge' | How to combine 'matlab_path' with the environment's 'add_path'. 'merge' (default) puts the stage's first, then the environment's; 'replace' uses the environment's only when the stage names none of its own; 'ignore' never uses the environment's. |
| `script_path`           | str                                   | yes      |         | Path to the MATLAB script to run.                                                                                                                                                                                                                    |

### `mermaid-export`

Model class: `MermaidExportStage`

A diagram the Mermaid CLI draws from its text, e.g., a PDF for a
paper.

The CLI comes from its environment, an npm or Bun one with
`@mermaid-js/mermaid-cli` in its package.json, so its version is
locked with the project.

| Kind-specific parameter | Type                    | Required | Default | Description                                                                      |
| ----------------------- | ----------------------- | -------- | ------- | -------------------------------------------------------------------------------- |
| `outputs`               | list[str \| PathOutput] | yes      |         | The file to export, whose extension says what format, e.g., 'figures/setup.png'. |
| `source_path`           | str                     | yes      |         | The Mermaid file to draw, e.g., 'figures/setup.mmd'.                             |
| `config_path`           | str \| None             | no       | null    | Mermaid configuration JSON file, e.g., for its theme.                            |

### `myst`

Model class: `MystStage`

A stage that builds a MyST project, or one document in it.

Its target is the project's folder, i.e., where its `myst.yml` is,
the `myst.yml` itself, or a document in the project, which builds
only that document's exports, as `myst build` does given a file.
It builds with `calkit myst build`, which checks MyST comes from the
stage's environment, or is a declared requirement, and works out the
values its documents show and where what they show came from first.
Its documents, their `myst.yml`, and the files they show or include
are found when the pipeline compiles, so they're inputs without being
listed, and Calkit's MyST plugin is written then too.

Its outputs are what `myst build` writes with its arguments, e.g.,
`_build/site` for a site, and its exports where `myst.yml` or a
document's front matter puts them, or `_build/exports`, stored as
`output_storage` says, unless `outputs` lists others.

| Kind-specific parameter | Type                          | Required | Default | Description                                                                                            |
| ----------------------- | ----------------------------- | -------- | ------- | ------------------------------------------------------------------------------------------------------ |
| `target_path`           | str                           | yes      |         | Path to the MyST project's folder, its myst.yml, or a document in it to build alone.                   |
| `args`                  | list[str]                     | no       |         | Extra arguments passed to 'myst build', e.g., ['--site'].                                              |
| `output_storage`        | Literal['git', 'dvc'] \| None | no       | 'dvc'   | Where to store what it builds, unless outputs lists what it builds, or nowhere, as no output, if null. |

### `pptx-export`

Model class: `PptxExportStage`

Figures exported from slides in a PowerPoint file, e.g., PDFs or
PNGs, each cropped to what's drawn on it.

Its environment says which app exports them: LibreOffice in a Docker
environment, e.g., one with the `ghcr.io/calkit/libreoffice` image,
or the app a system environment requires, PowerPoint or LibreOffice.
`_system` takes whichever is installed, so it can export differently
from machine to machine.

The figures, values, and tables the file's shapes are linked to, e.g.,
with 'calkit:figures/rates.png?kind=figure' as a picture's alt text
title, are put in first, so they're inputs too.

| Kind-specific parameter | Type                     | Required | Default    | Description                                                                                                                    |
| ----------------------- | ------------------------ | -------- | ---------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `environment`           | str                      | no       | '\_system' | Name of the environment in which to run this stage.                                                                            |
| `outputs`               | list[str \| SlideOutput] | yes      |            | Files to export, each with the slide it shows, e.g., {path: figures/setup.png, slide: 3}. A PDF without one shows every slide. |
| `source_path`           | str                      | yes      |            | The PowerPoint file to export from.                                                                                            |
| `dpi`                   | int \| None              | no       | null       | Resolution of an exported PNG.                                                                                                 |
| `trim`                  | bool \| None             | no       | null       | Crop each slide to what's drawn on it, which it does unless a PDF shows several or the whole deck.                             |

### `procedure`

Model class: `ProcedureStage`

A procedure carried out by a person, as a pipeline stage.

Not everything can be automated. A sample prepared by hand, a rig
switched on and read off, a survey administered: the work is real and
everything downstream rests on it, but nothing in the pipeline knows
whether it has happened. Declaring it as a stage puts a manual step
where automated ones are: running the pipeline walks the person
through the procedure's steps, prompting for whatever it asks them to
record, and the run log becomes an output the next stage reads like
any other.

The log is a directory of one CSV per run, kept in Git rather than
DVC, and never cleared before a run: earlier runs are data, not stale
output. Declaring further `outputs` is allowed for a procedure that
writes something else too, e.g., a file the instrument saves.

| Kind-specific parameter | Type | Required | Default    | Description                                                                                               |
| ----------------------- | ---- | -------- | ---------- | --------------------------------------------------------------------------------------------------------- |
| `environment`           | str  | no       | '\_system' | Name of the environment in which to run this stage.                                                       |
| `procedure_name`        | str  | yes      |            | Name of the procedure to carry out, as it is keyed under 'procedures' in calkit.yaml.                     |
| `no_commit`             | bool | no       | False      | Do not commit the run log after each step. The log is still written; only the commit per step is skipped. |

### `python-script`

Model class: `PythonScriptStage`

| Kind-specific parameter | Type              | Required | Default    | Description                                                                                                                                                                                                                             |
| ----------------------- | ----------------- | -------- | ---------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `environment`           | str               | no       | '\_inline' | Name of the environment in which to run this stage. Omit it to run the script with uv in the environment its '# /// script' block declares (PEP 723), locked in a '.lock' file beside it.                                               |
| `script_path`           | str               | yes      |            | Path to the Python script to run.                                                                                                                                                                                                       |
| `detect_inputs`         | bool \| list[str] | no       | False      | Detect the files the script reads, e.g., local modules it imports, before it runs, so they needn't be listed in 'inputs'. A list of files detects from them instead. Detection reruns when the script or what it last detected changes. |
| `args`                  | list[str]         | no       |            | Arguments passed to the script, each item one argument.                                                                                                                                                                                 |

### `quarto`

Model class: `QuartoStage`

A stage that renders a Quarto document.

Calkit controls only what belongs on the CLI: which environment to
render in, the target document, and (optionally) the output format and
extra `quarto render` arguments. The output format(s) and any other
rendering behavior are left to the document/`_quarto.yml` metadata, so
there is no redundancy between the pipeline definition and the doc.

Outputs are declared explicitly via `outputs` rather than parsed out
of the Quarto document, since a document can emit multiple formats to
arbitrary paths. As with other stages, plain string outputs are
DVC-cached by default; use a `PathOutput` to store an output with Git
instead.

It renders with `calkit quarto render`, which checks Quarto comes from
the stage's environment, or is a declared requirement, and resolves the
values the document shows with the `ckvalue` shortcode first. A notebook
rendered with `--execute` is depended on with its outputs stripped,
like a notebook stage's, since rendering writes them back into it.
Otherwise Quarto shows the outputs saved in it, so they're depended on
too.

| Kind-specific parameter | Type        | Required | Default | Description                                                                                        |
| ----------------------- | ----------- | -------- | ------- | -------------------------------------------------------------------------------------------------- |
| `target_path`           | str         | yes      |         | Path to the Quarto document to render.                                                             |
| `to`                    | str \| None | no       | null    | Output format, passed to 'quarto render --to'. Defaults to what the document's metadata specifies. |
| `args`                  | list[str]   | no       |         | Extra arguments passed to 'quarto render'.                                                         |

### `questions-to-latex`

Model class: `QuestionsToLatexStage`

The project's questions and answers, rendered for a LaTeX document.

Its inputs are the questions from `calkit.yaml` and every file they
cite as evidence, added when the pipeline is compiled, so the output
reruns when an answer or a value it reads changes.

| Kind-specific parameter | Type                    | Required | Default     | Description                                                                                                        |
| ----------------------- | ----------------------- | -------- | ----------- | ------------------------------------------------------------------------------------------------------------------ |
| `environment`           | str                     | no       | '\_system'  | Name of the environment in which to run this stage.                                                                |
| `wdir`                  | None                    | no       | null        | Not supported; the stage reads the project's calkit.yaml and evidence from the project root.                       |
| `outputs`               | list[str \| PathOutput] | no       |             | Paths this stage produces.                                                                                         |
| `command_name`          | str                     | no       | 'questions' | Name of the LaTeX command the document quotes questions through, e.g., 'questions' for \questions[staging.answer]. |

### `r-script`

Model class: `RScriptStage`

| Kind-specific parameter | Type              | Required | Default | Description                                                                                                                                                                                                                     |
| ----------------------- | ----------------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `script_path`           | str               | yes      |         | Path to the R script to run.                                                                                                                                                                                                    |
| `detect_inputs`         | bool \| list[str] | no       | False   | Detect the files the script reads, e.g., files it sources, before it runs, so they needn't be listed in 'inputs'. A list of files detects from them instead. Detection reruns when the script or what it last detected changes. |
| `args`                  | list[str]         | no       |         | Arguments passed to the script, each item one argument.                                                                                                                                                                         |

### `references-check`

Model class: `ReferencesCheckStage`

Whether the references a document cites are real.

Its inputs are the target document, the files it inputs, and the
bibliographies it names, or `calkit.yaml` and the collections it
declares if it names none, all found when the pipeline is compiled.
Its outputs are that document's report, by default under
`.calkit/reference-checks`, and beside it the services' responses
the report is based on. The responses are kept between runs and
reused, since the services' answers change over time, so a rerun
reproduces the report and asks only about what's new. One stage
checks one document, so a project with two papers has one of these
each and each goes out of date on its own.

| Kind-specific parameter | Type                    | Required | Default    | Description                                                                                                                                         |
| ----------------------- | ----------------------- | -------- | ---------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| `environment`           | str                     | no       | '\_system' | Where to run the check. Defaults to the system, which is where the Calkit running the pipeline already is.                                          |
| `wdir`                  | None                    | no       | null       | Not supported; the stage reads the project's calkit.yaml and documents from the project root.                                                       |
| `outputs`               | list[str \| PathOutput] | no       |            | Paths this stage produces.                                                                                                                          |
| `target_path`           | str                     | yes      |            | What to check: a .tex or Markdown document, the PDF a stage builds from one, or a .bib file, whose every entry is checked.                          |
| `offline`               | bool                    | no       | False      | Use only the recorded responses instead of calling out to Crossref, DataCite, OpenAlex, and arXiv, e.g., where the pipeline runs without a network. |

### `sbatch`

Model class: `SBatchStage`

| Kind-specific parameter | Type                          | Required | Default | Description                                             |
| ----------------------- | ----------------------------- | -------- | ------- | ------------------------------------------------------- |
| `script_path`           | str                           | yes      |         | Path to the script to submit.                           |
| `args`                  | list[str]                     | no       |         | Arguments passed to the script, each item one argument. |
| `sbatch_options`        | list[str]                     | no       |         | Options passed to sbatch.                               |
| `log_path`              | str \| None                   | no       | null    | Path at which to write the job log.                     |
| `log_storage`           | Literal['git', 'dvc'] \| None | no       | 'git'   | Where to store the job log.                             |

### `shell-command`

Model class: `ShellCommandStage`

| Kind-specific parameter | Type                         | Required | Default | Description                                                                                                                                                                                                                      |
| ----------------------- | ---------------------------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `command`               | str                          | yes      |         | Shell command to run.                                                                                                                                                                                                            |
| `detect_inputs`         | bool \| list[str]            | no       | False   | Detect the files the command reads, e.g., scripts it runs, before it runs, so they needn't be listed in 'inputs'. A list of files detects from them instead. Detection reruns when the command or what it last detected changes. |
| `shell`                 | Literal['sh', 'bash', 'zsh'] | no       | 'bash'  | Shell in which to run the command.                                                                                                                                                                                               |

### `shell-script`

Model class: `ShellScriptStage`

| Kind-specific parameter | Type                         | Required | Default | Description                                                                                                                                                                                                                       |
| ----------------------- | ---------------------------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `script_path`           | str                          | yes      |         | Path to the shell script to run.                                                                                                                                                                                                  |
| `detect_inputs`         | bool \| list[str]            | no       | False   | Detect the files the script reads, e.g., scripts it sources, before it runs, so they needn't be listed in 'inputs'. A list of files detects from them instead. Detection reruns when the script or what it last detected changes. |
| `args`                  | list[str]                    | no       |         | Arguments passed to the script, each item one argument.                                                                                                                                                                           |
| `shell`                 | Literal['sh', 'bash', 'zsh'] | no       | 'bash'  | Shell in which to run the script.                                                                                                                                                                                                 |

### `typst`

Model class: `TypstStage`

A stage that compiles a Typst document to a PDF.

It compiles with the project's folder as Typst's root, so the document
and Calkit's library, written where each of its Typst files imports it
from when the pipeline compiles, read the project's files by their
paths relative to the project. Its inputs, without being listed, are
the Typst files it imports or includes, the library, and the files
they read with `ckvalue`, `ckfigure`, `cktable`, and
`ckinclude`, or with Typst's own functions, e.g., `image`, given
the path as written. A file Calkit's functions read that isn't there
and nothing makes shows as `??`, or a placeholder, rather than
stopping the compile.

Typst comes from the stage's environment, e.g., `typst` in a Pixi or
Conda one, or the machine's with `_system`.

| Kind-specific parameter | Type                          | Required | Default | Description                                                                 |
| ----------------------- | ----------------------------- | -------- | ------- | --------------------------------------------------------------------------- |
| `target_path`           | str                           | yes      |         | Path to the .typ file to compile.                                           |
| `output_path`           | str \| None                   | no       | null    | Path to write the PDF to. Defaults to the target's, with a .pdf extension.  |
| `args`                  | list[str]                     | no       |         | Extra arguments passed to 'typst compile', e.g., ['--input', 'draft=true']. |
| `output_storage`        | Literal['git', 'dvc'] \| None | no       | 'dvc'   | Where to store the resulting PDF.                                           |

### `word-to-pdf`

Model class: `WordToPdfStage`

| Kind-specific parameter | Type | Required | Default    | Description                                         |
| ----------------------- | ---- | -------- | ---------- | --------------------------------------------------- |
| `environment`           | str  | no       | '\_system' | Name of the environment in which to run this stage. |
| `word_doc_path`         | str  | yes      |            | Path to the Word document to convert.               |

### Nested parameter types

Some parameters above take objects rather than plain values. The properties of each are described below.

#### `EnvVarInput`

An environment variable whose value a stage's results depend on.

The value is hashed, not stored, into a file the stage depends on, so
changing it reruns the stage. A short or guessable value could be
recovered from its hash, so this isn't a way to keep one secret.
It is read where `calkit run` runs, from the project's `env_vars`,
the environment or `.env`, even for a stage that runs on another
machine.

| Parameter | Type               | Required | Default | Description                       |
| --------- | ------------------ | -------- | ------- | --------------------------------- |
| `kind`    | Literal['env-var'] | yes      |         | Always 'env-var'.                 |
| `name`    | str                | yes      |         | Name of the environment variable. |

#### `ScheduleInput`

A schedule a stage runs on, e.g., once a day.

Every compile writes the current period, e.g., today's date, to a file
the stage depends on, so the stage reruns once each period and is
skipped until the next one starts. The stage can read the file to learn
which period it's running for, e.g.,
`.calkit/local/current-periods/1-day-utc.txt` holds `2026-10-20` on
that day. A period of more than one unit, e.g., '3 days', is counted
from the start of 1970 (or for weeks, its first Monday), so every machine
agrees where one starts, and is written as its first unit, e.g., the day
it starts. Set `CALKIT_NOW` to an ISO 8601 time to compile as if it
were then, e.g., to redo a past day.

| Parameter  | Type                | Required | Default | Description                                                                                                                                                                                                                                                                      |
| ---------- | ------------------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `kind`     | Literal['schedule'] | yes      |         | Always 'schedule'.                                                                                                                                                                                                                                                               |
| `period`   | str                 | yes      |         | How often the stage runs, i.e., once per this period, e.g., '1 day', '1d', '6 hours', '2w', or 'monthly'. Units are minutes, hours, days, weeks (starting on Monday), half-months (starting on the 1st and 15th), months, quarters, and years; 'm' is a minute and 'mo' a month. |
| `timezone` | str                 | no       | 'UTC'   | Time zone periods start in, e.g., 'America/New_York'.                                                                                                                                                                                                                            |

#### `FilePartInput`

Part of a file a stage depends on, rather than all of it.

In a YAML, JSON, or TOML file, it's the value under a key, compared by
what it means rather than as text, so comments, formatting, and changes
elsewhere in the file don't rerun the stage. With no `key`, it's all of
the file, still ignoring comments and formatting, which works for a
Python file too. In any text file, it can be a range of lines, compared
as text. A Python function, class, or variable is a `python-object`
input instead, and lines marked in the file, which can move, are a
`fragment` one.

If another stage makes the file, this stage depends on all of it, since
it has to run after that one.

| Parameter | Type                                   | Required | Default | Description                                                                                                                                                                              |
| --------- | -------------------------------------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `kind`    | Literal['file-part']                   | yes      |         | Always 'file-part'.                                                                                                                                                                      |
| `path`    | str                                    | yes      |         | Path to the file: YAML, JSON, or TOML for a key or all of it, Python for all of it, or any text file for lines. An iterated stage can name one for each item, e.g., 'cases/{case}.yaml'. |
| `key`     | str \| list[str] \| None               | no       | null    | What the stage uses from the file: a key, with nested ones joined by dots, e.g., 'turbine.tilt'. Can be a list, and can use an iterated stage's values. Defaults to all of the file.     |
| `lines`   | int \| str \| list[int \| str] \| None | no       | null    | Instead of a key, the lines the stage uses, counting from 1, e.g., '12-40', or a list of them. Lines added above them change the part, so update this when they move.                    |

#### `PythonObjectInput`

A function, class, or variable in a Python file that a stage depends
on, rather than all of the file.

It's compared by what it means rather than as text, so comments,
docstrings, formatting, and the rest of the file can change without
rerunning the stage. It includes whatever it uses from the same file, and
everything that runs when the file is imported. Imports are compared as
written, so a module of the project's own that it imports needs to be an
input too.

If another stage makes the file, this stage depends on all of it, since
it has to run after that one.

| Parameter | Type                     | Required | Default | Description                                                                                                               |
| --------- | ------------------------ | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------- |
| `kind`    | Literal['python-object'] | yes      |         | Always 'python-object'.                                                                                                   |
| `path`    | str                      | yes      |         | Path to the Python file. An iterated stage can name one for each item, e.g., 'models/{model}.py'.                         |
| `name`    | str \| list[str]         | yes      |         | The name of the function, class, or variable, e.g., 'load_config'. Can be a list, and can use an iterated stage's values. |

#### `FragmentInput`

Lines marked as a fragment of a text file, which a stage depends on
rather than all of the file.

The markers are comments in the file's own language, each on a line of
its own, e.g., `# calkit fragment name=fit` before the lines and
`# /calkit fragment` after them, so the fragment follows the lines as
the rest of the file changes. In LaTeX, a `ckfragment` environment can
mark them instead. It's compared as text.

If another stage makes the file, this stage depends on all of it, since
it has to run after that one.

| Parameter | Type                | Required | Default | Description                                                                                                     |
| --------- | ------------------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------- |
| `kind`    | Literal['fragment'] | yes      |         | Always 'fragment'.                                                                                              |
| `path`    | str                 | yes      |         | Path to the text file. An iterated stage can name one for each item, e.g., 'models/{model}.m'.                  |
| `name`    | str \| list[str]    | yes      |         | The fragment's name, as marked in the file, e.g., 'fit'. Can be a list, and can use an iterated stage's values. |

#### `ListFile`

A file listing more of a stage's inputs or outputs, e.g., ones only
the code knows.

A JSON or YAML file holds a list, each entry written as it would be in
the stage, and a `.txt` file holds a path per line. An iterated
stage can name a file for each item, so its items can read and make
different files.

| Parameter | Type                 | Required | Default | Description                                                                                                                                                      |
| --------- | -------------------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `kind`    | Literal['list-file'] | yes      |         | Always 'list-file'.                                                                                                                                              |
| `path`    | str                  | yes      |         | Path to the file, a JSON or YAML list, or a '.txt' file with a path per line. An iterated stage can name one for each item, e.g., 'analysis/{case}/inputs.json'. |

#### `PathInput`

An input written as an object carrying a path.

Prefer a plain path string. This exists so a stage keeps working when an
output is copied verbatim into another stage's `inputs`, which is how
entries like `{path: ..., storage: ...}` show up in the wild. Only
`path` is used: an input is a dependency wherever it happens to be
stored, so the other keys are carried along and ignored.

Extra keys are allowed deliberately, both to tolerate whatever came along
with a copied output and to leave room for object inputs that aren't
paths at all, e.g., a database table. They are kept rather than dropped,
since a stage rewritten back to calkit.yaml (see
`Pipeline.convert_sbatch_stages`) would otherwise silently lose them.

| Parameter | Type | Required | Default | Description                          |
| --------- | ---- | -------- | ------- | ------------------------------------ |
| `path`    | str  | yes      |         | Path to the input file or directory. |

#### `InputsFromStageOutputs`

| Parameter            | Type | Required | Default | Description                                                                                                                                                                                                                                                                          |
| -------------------- | ---- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `from_stage_outputs` | str  | yes      |         | Name of a stage whose outputs are inputs to this one, including those listed in files. One item of an iterated stage can be named like 'stage@item', as for 'calkit run', and an iterated stage can name one by its values, like 'stage@{case}', so each of its items takes its own. |

#### `PathOutput`

| Parameter           | Type                                     | Required | Default | Description                                                                                                     |
| ------------------- | ---------------------------------------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------- |
| `path`              | str                                      | yes      |         | Path to the output file or directory.                                                                           |
| `storage`           | Literal['git', 'dvc', 'dvc-zip'] \| None | no       | 'dvc'   | Where to store this output. Use null to leave it untracked.                                                     |
| `delete_before_run` | bool                                     | no       | True    | Delete this output before the stage runs.                                                                       |
| `ignore`            | list[str] \| None                        | no       | null    | Files to leave out of this output directory (neither stored nor hashed), as .gitignore patterns relative to it. |

#### `StageIteration`

A model for the `iterate_over` key in a stage definition.

If `arg_name` is a list, `values` also must be a list of lists with
each sublist the length of `arg_name`, or, when it names two, date
ranges, whose periods' windows give its start and end.

Values can also be rows of a table, e.g., a site's name and location,
each with the same keys. A stage refers to a row's first value as,
e.g., `{site}`, which also names its items, and to the others by
key, e.g., `{site.lat}`.

| Parameter  | Type                                                                                                                                                   | Required | Default | Description                                                                                                                                                                                                                                            |
| ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `arg_name` | str \| list[str]                                                                                                                                       | yes      |         | Name(s) of the argument(s) to substitute into the stage's command and paths.                                                                                                                                                                           |
| `values`   | list[int \| float \| str \| RangeIteration \| DateRangeIteration \| ParameterIteration \| list[int \| float \| str] \| dict[str, int \| float \| str]] | yes      |         | Values over which to iterate.                                                                                                                                                                                                                          |
| `exclude`  | list[int \| float \| str \| dict[str, int \| float \| str]] \| None                                                                                    | no       | null    | Items to leave out, each as the values an item has, by arg name, from this iteration or another of the stage's, e.g., {site: A, start: 2025-03-15}, or for a single 'arg_name', just its value. An item with all of an exclusion's values is left out. |

#### `StageSchedulerOptions`

Parameters for running a stage on a job scheduler (SLURM or PBS).

The environment-level `default_options` are applied by `calkit
scheduler batch` at submission time, in the mode `env_default_options`
names: `replace` (the default) uses them only when the stage names
none of its own, `merge` puts them before the stage's, and `ignore`
never applies them.

`setup` and `env_default_setup` were once written here too. They
belong to the stage, not to the scheduler: a stage on a `system`
environment has setup commands and no scheduler at all. They are still
accepted here and hoisted onto the stage when it loads.

| Parameter             | Type                                  | Required | Default   | Description                                                                                                                                    |
| --------------------- | ------------------------------------- | -------- | --------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `options`             | list[str] \| None                     | no       | null      | Options passed to the scheduler at submission.                                                                                                 |
| `setup`               | list[str] \| None                     | no       | null      | Deprecated; set 'setup' on the stage itself. Setup commands are not a scheduler concept, and a stage on a 'system' environment needs them too. |
| `env_default_options` | Literal['ignore', 'replace', 'merge'] | no       | 'replace' | How to combine 'options' with the environment's default_options.                                                                               |
| `env_default_setup`   | Literal['ignore', 'replace', 'merge'] | no       | 'replace' | Deprecated; set 'env_default_setup' on the stage itself, alongside its 'setup'.                                                                |
| `log_path`            | str \| None                           | no       | null      | Path at which to write the job log.                                                                                                            |
| `log_storage`         | Literal['git', 'dvc'] \| None         | no       | 'git'     | Where to store the job log.                                                                                                                    |

#### `SystemNumberRequirement`

A bound on a numeric property of the machine.

A property can't be installed, so there is nothing to name and nothing
to fix: the check either passes on this machine or reports what it
found against what was asked for.

At least one of `min` and `max` must be given. To record a property
that results depend on rather than constrain it, add it to a
`system` environment's `lock`.

| Parameter     | Type                              | Required | Default | Description                                         |
| ------------- | --------------------------------- | -------- | ------- | --------------------------------------------------- |
| `kind`        | Literal['cpu-count', 'memory-gb'] | yes      |         | Which numeric property of the machine to constrain. |
| `min`         | float \| None                     | no       | null    | Smallest acceptable value, inclusive.               |
| `max`         | float \| None                     | no       | null    | Largest acceptable value, inclusive.                |
| `description` | str \| None                       | no       | null    |                                                     |

#### `SystemValueRequirement`

A constraint on a string-valued property of the machine.

`equals` matches exactly and `matches` as a glob, both
case-insensitively, and a list of values means any of them will do.
`version_spec` compares as a version, for properties like
`os-version` and `calkit-python-version` where '>=' means
something.

`gpu-name`, `gpu-vendor` ('amd', 'nvidia' or 'apple') and
`gpu-arch` (e.g., 'gfx1201' or 'sm_89') describe the machine's GPUs,
and are met when any one of them meets the constraint.

At least one of `equals`, `matches` and `version_spec` must be
given. To record a property that results depend on rather than
constrain it, add it to a `system` environment's `lock`.

| Parameter      | Type                                                                                                                                                                              | Required | Default | Description                                                                                                           |
| -------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------- |
| `kind`         | Literal['os', 'os-version', 'platform', 'machine', 'processor', 'hostname', 'machine-id', 'calkit-python-version', 'python-implementation', 'gpu-name', 'gpu-vendor', 'gpu-arch'] | yes      |         | Which property of the machine to constrain.                                                                           |
| `equals`       | str \| list[str] \| None                                                                                                                                                          | no       | null    | Value the property must have, matched case-insensitively. A list means any one of them is acceptable.                 |
| `version_spec` | str \| None                                                                                                                                                                       | no       | null    | PEP 440 version specifier the property must satisfy, e.g., '>=3.11'. For properties that are versions.                |
| `matches`      | str \| list[str] \| None                                                                                                                                                          | no       | null    | Glob the property must match, case-insensitively, e.g., `*.cluster.edu` for a hostname. A list means any one of them. |
| `description`  | str \| None                                                                                                                                                                       | no       | null    |                                                                                                                       |

#### `SetupRequirement`

A `setup` requirement, whose `name` may be omitted.

Without a `name`, Calkit derives a stable `setup-<hash>` one from
`check_command`.

| Parameter       | Type                     | Required | Default | Description                                                                                                                                                                                                                                                                                                                                                    |
| --------------- | ------------------------ | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `kind`          | Literal['setup']         | no       | 'setup' |                                                                                                                                                                                                                                                                                                                                                                |
| `name`          | str \| None              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `check_command` | str \| None              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `setup_command` | str \| None              | no       | null    | Command that sets the requirement up, offered on a terminal and printed as the fix otherwise. For an 'app', it installs it, e.g., 'brew install colima', in place of any installer Calkit has for it. For an 'env-var', it's run before the value is asked for, e.g., 'claude setup-token'. For an 'env-var-path', it's offered when the search finds nothing. |
| `cache_ttl`     | str \| int \| None       | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `description`   | str \| None              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `default`       | str \| None              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `version_spec`  | str \| None              | no       | null    | Version specifier an 'app' must satisfy, e.g., '>=2.40'. A string requirement like 'git>=2.40' is shorthand for this.                                                                                                                                                                                                                                          |
| `account_id`    | str \| None              | no       | null    | AWS account ID that 'aws-credentials' must be for. Quote it so YAML keeps any leading zeros.                                                                                                                                                                                                                                                                   |
| `profile`       | str \| None              | no       | null    | AWS profile 'aws-credentials' are checked with, if not the default.                                                                                                                                                                                                                                                                                            |
| `search_paths`  | str \| list[str] \| None | no       | null    | Glob patterns for where an 'env-var-path' is usually found, which may use `~` and environmental variables, e.g., `~/apps/MyApp_*/MyApp.exe`. Matches are suggested, and the version that sorts highest in a pattern comes first.                                                                                                                               |
| `path`          | str \| list[str] \| None | no       | null    | Font files a 'font' needs installed, by their paths in the project, which may be folders or glob patterns, e.g., `fonts/CharisSIL-*.ttf`, so they can be installed where they're missing. Without one, the font is found by its family 'name'.                                                                                                                 |
| `record`        | bool \| Literal['hash']  | no       | False   | What a run records of an 'env-var' or 'env-var-path' value, which is never used to decide whether a stage is out of date: false (default) only that it was set, true the value, or 'hash' its SHA-256, which a short or guessable value can be recovered from. Declare a value that changes outputs as an input instead.                                       |
| `release`       | str \| list[str] \| None | no       | null    | MATLAB release a 'matlab' requirement needs, e.g., 'R2024b', or those it allows, e.g., '>=R2024b,<R2026a' or a list of either, the newest installed of which is used.                                                                                                                                                                                          |
| `products`      | list[str] \| None        | no       | null    | MATLAB products, e.g., toolboxes, a 'matlab' requirement needs, as MathWorks names them, e.g., 'Parallel Computing Toolbox'.                                                                                                                                                                                                                                   |
| `notes`         | str \| None              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |

#### `FontRequirement`

A `font` requirement, whose `name` may be omitted if it has a
`path`, in which case it's named after that.

| Parameter       | Type                     | Required | Default | Description                                                                                                                                                                                                                                                                                                                                                    |
| --------------- | ------------------------ | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `kind`          | Literal['font']          | no       | 'font'  |                                                                                                                                                                                                                                                                                                                                                                |
| `name`          | str \| None              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `check_command` | str \| None              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `setup_command` | str \| None              | no       | null    | Command that sets the requirement up, offered on a terminal and printed as the fix otherwise. For an 'app', it installs it, e.g., 'brew install colima', in place of any installer Calkit has for it. For an 'env-var', it's run before the value is asked for, e.g., 'claude setup-token'. For an 'env-var-path', it's offered when the search finds nothing. |
| `cache_ttl`     | str \| int \| None       | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `description`   | str \| None              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `default`       | str \| None              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `version_spec`  | str \| None              | no       | null    | Version specifier an 'app' must satisfy, e.g., '>=2.40'. A string requirement like 'git>=2.40' is shorthand for this.                                                                                                                                                                                                                                          |
| `account_id`    | str \| None              | no       | null    | AWS account ID that 'aws-credentials' must be for. Quote it so YAML keeps any leading zeros.                                                                                                                                                                                                                                                                   |
| `profile`       | str \| None              | no       | null    | AWS profile 'aws-credentials' are checked with, if not the default.                                                                                                                                                                                                                                                                                            |
| `search_paths`  | str \| list[str] \| None | no       | null    | Glob patterns for where an 'env-var-path' is usually found, which may use `~` and environmental variables, e.g., `~/apps/MyApp_*/MyApp.exe`. Matches are suggested, and the version that sorts highest in a pattern comes first.                                                                                                                               |
| `path`          | str \| list[str] \| None | no       | null    | Font files a 'font' needs installed, by their paths in the project, which may be folders or glob patterns, e.g., `fonts/CharisSIL-*.ttf`, so they can be installed where they're missing. Without one, the font is found by its family 'name'.                                                                                                                 |
| `record`        | bool \| Literal['hash']  | no       | False   | What a run records of an 'env-var' or 'env-var-path' value, which is never used to decide whether a stage is out of date: false (default) only that it was set, true the value, or 'hash' its SHA-256, which a short or guessable value can be recovered from. Declare a value that changes outputs as an input instead.                                       |
| `release`       | str \| list[str] \| None | no       | null    | MATLAB release a 'matlab' requirement needs, e.g., 'R2024b', or those it allows, e.g., '>=R2024b,<R2026a' or a list of either, the newest installed of which is used.                                                                                                                                                                                          |
| `products`      | list[str] \| None        | no       | null    | MATLAB products, e.g., toolboxes, a 'matlab' requirement needs, as MathWorks names them, e.g., 'Parallel Computing Toolbox'.                                                                                                                                                                                                                                   |
| `notes`         | str \| None              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |

#### `AwsCredentialsRequirement`

An `aws-credentials` requirement, whose `name` may be omitted.

| Parameter       | Type                       | Required | Default           | Description                                                                                                                                                                                                                                                                                                                                                    |
| --------------- | -------------------------- | -------- | ----------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `kind`          | Literal['aws-credentials'] | no       | 'aws-credentials' |                                                                                                                                                                                                                                                                                                                                                                |
| `name`          | str \| None                | no       | null              |                                                                                                                                                                                                                                                                                                                                                                |
| `check_command` | str \| None                | no       | null              |                                                                                                                                                                                                                                                                                                                                                                |
| `setup_command` | str \| None                | no       | null              | Command that sets the requirement up, offered on a terminal and printed as the fix otherwise. For an 'app', it installs it, e.g., 'brew install colima', in place of any installer Calkit has for it. For an 'env-var', it's run before the value is asked for, e.g., 'claude setup-token'. For an 'env-var-path', it's offered when the search finds nothing. |
| `cache_ttl`     | str \| int \| None         | no       | null              |                                                                                                                                                                                                                                                                                                                                                                |
| `description`   | str \| None                | no       | null              |                                                                                                                                                                                                                                                                                                                                                                |
| `default`       | str \| None                | no       | null              |                                                                                                                                                                                                                                                                                                                                                                |
| `version_spec`  | str \| None                | no       | null              | Version specifier an 'app' must satisfy, e.g., '>=2.40'. A string requirement like 'git>=2.40' is shorthand for this.                                                                                                                                                                                                                                          |
| `account_id`    | str \| None                | no       | null              | AWS account ID that 'aws-credentials' must be for. Quote it so YAML keeps any leading zeros.                                                                                                                                                                                                                                                                   |
| `profile`       | str \| None                | no       | null              | AWS profile 'aws-credentials' are checked with, if not the default.                                                                                                                                                                                                                                                                                            |
| `search_paths`  | str \| list[str] \| None   | no       | null              | Glob patterns for where an 'env-var-path' is usually found, which may use `~` and environmental variables, e.g., `~/apps/MyApp_*/MyApp.exe`. Matches are suggested, and the version that sorts highest in a pattern comes first.                                                                                                                               |
| `path`          | str \| list[str] \| None   | no       | null              | Font files a 'font' needs installed, by their paths in the project, which may be folders or glob patterns, e.g., `fonts/CharisSIL-*.ttf`, so they can be installed where they're missing. Without one, the font is found by its family 'name'.                                                                                                                 |
| `record`        | bool \| Literal['hash']    | no       | False             | What a run records of an 'env-var' or 'env-var-path' value, which is never used to decide whether a stage is out of date: false (default) only that it was set, true the value, or 'hash' its SHA-256, which a short or guessable value can be recovered from. Declare a value that changes outputs as an input instead.                                       |
| `release`       | str \| list[str] \| None   | no       | null              | MATLAB release a 'matlab' requirement needs, e.g., 'R2024b', or those it allows, e.g., '>=R2024b,<R2026a' or a list of either, the newest installed of which is used.                                                                                                                                                                                          |
| `products`      | list[str] \| None          | no       | null              | MATLAB products, e.g., toolboxes, a 'matlab' requirement needs, as MathWorks names them, e.g., 'Parallel Computing Toolbox'.                                                                                                                                                                                                                                   |
| `notes`         | str \| None                | no       | null              |                                                                                                                                                                                                                                                                                                                                                                |

#### `MatlabRequirement`

A `matlab` requirement, whose `name` may be omitted.

| Parameter       | Type                     | Required | Default  | Description                                                                                                                                                                                                                                                                                                                                                    |
| --------------- | ------------------------ | -------- | -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `kind`          | Literal['matlab']        | no       | 'matlab' |                                                                                                                                                                                                                                                                                                                                                                |
| `name`          | str \| None              | no       | null     |                                                                                                                                                                                                                                                                                                                                                                |
| `check_command` | str \| None              | no       | null     |                                                                                                                                                                                                                                                                                                                                                                |
| `setup_command` | str \| None              | no       | null     | Command that sets the requirement up, offered on a terminal and printed as the fix otherwise. For an 'app', it installs it, e.g., 'brew install colima', in place of any installer Calkit has for it. For an 'env-var', it's run before the value is asked for, e.g., 'claude setup-token'. For an 'env-var-path', it's offered when the search finds nothing. |
| `cache_ttl`     | str \| int \| None       | no       | null     |                                                                                                                                                                                                                                                                                                                                                                |
| `description`   | str \| None              | no       | null     |                                                                                                                                                                                                                                                                                                                                                                |
| `default`       | str \| None              | no       | null     |                                                                                                                                                                                                                                                                                                                                                                |
| `version_spec`  | str \| None              | no       | null     | Version specifier an 'app' must satisfy, e.g., '>=2.40'. A string requirement like 'git>=2.40' is shorthand for this.                                                                                                                                                                                                                                          |
| `account_id`    | str \| None              | no       | null     | AWS account ID that 'aws-credentials' must be for. Quote it so YAML keeps any leading zeros.                                                                                                                                                                                                                                                                   |
| `profile`       | str \| None              | no       | null     | AWS profile 'aws-credentials' are checked with, if not the default.                                                                                                                                                                                                                                                                                            |
| `search_paths`  | str \| list[str] \| None | no       | null     | Glob patterns for where an 'env-var-path' is usually found, which may use `~` and environmental variables, e.g., `~/apps/MyApp_*/MyApp.exe`. Matches are suggested, and the version that sorts highest in a pattern comes first.                                                                                                                               |
| `path`          | str \| list[str] \| None | no       | null     | Font files a 'font' needs installed, by their paths in the project, which may be folders or glob patterns, e.g., `fonts/CharisSIL-*.ttf`, so they can be installed where they're missing. Without one, the font is found by its family 'name'.                                                                                                                 |
| `record`        | bool \| Literal['hash']  | no       | False    | What a run records of an 'env-var' or 'env-var-path' value, which is never used to decide whether a stage is out of date: false (default) only that it was set, true the value, or 'hash' its SHA-256, which a short or guessable value can be recovered from. Declare a value that changes outputs as an input instead.                                       |
| `release`       | str \| list[str] \| None | no       | null     | MATLAB release a 'matlab' requirement needs, e.g., 'R2024b', or those it allows, e.g., '>=R2024b,<R2026a' or a list of either, the newest installed of which is used.                                                                                                                                                                                          |
| `products`      | list[str] \| None        | no       | null     | MATLAB products, e.g., toolboxes, a 'matlab' requirement needs, as MathWorks names them, e.g., 'Parallel Computing Toolbox'.                                                                                                                                                                                                                                   |
| `notes`         | str \| None              | no       | null     |                                                                                                                                                                                                                                                                                                                                                                |

#### `Requirement`

Something that must be true of a machine before the project runs.

Seven kinds are supported:

- `app`: an executable that must be on `PATH`, optionally
  satisfying a `version_spec`. `setup_command` says how to install
  it, and is offered in place of any installer Calkit has for it.
- `env-var`: an environmental variable that must be defined.
  `setup_command` says how to get a value, e.g., a login flow that
  prints a token, and is offered before the value is asked for.
- `env-var-path`: an environmental variable holding a path that must
  exist, e.g., to a licensed app that can't be installed for the user.
  `search_paths` lists where it's usually found, to suggest.
  `setup_command` is offered when the search finds nothing.
- `setup`: a per-machine precondition that isn't a file---e.g.,
  the user must have authenticated a CLI like `gh auth login`.
  A `setup` requirement declares `check_command` (a shell command
  whose exit code determines whether it is satisfied) and
  `setup_command` (run on a TTY when the user agrees, or printed
  as a fix-it command otherwise). To run either inside a project
  environment, prefix it with `calkit xenv -n <env> --`.
  `cache_ttl` skips re-probing slow checks.
- `aws-credentials`: valid AWS credentials, optionally for a given
  `account_id` and `profile`, checked with
  `aws sts get-caller-identity`.
- `calkit-config`: a value that must be set in the user's Calkit
  configuration.
- `matlab`: MATLAB, optionally of a `release` and with
  `products`, e.g., toolboxes, which are offered with `mpm` when
  missing.
- `font`: a font that must be installed. With a `path`, it's font
  files in the project, found by file name in the machine's font
  folders, and what's missing is offered to be installed for the
  user. Without one, it's found by its family `name`, e.g.,
  'Charis SIL', and can't be installed.

These name a thing that must be present, so each has a `name`. The
properties of a machine that can't be installed, e.g., how many CPUs
it has or what OS it runs, are constrained by giving the property as
the `kind` instead, e.g., `kind: cpu-count` with a `min`.

| Parameter       | Type                                                                                                     | Required | Default | Description                                                                                                                                                                                                                                                                                                                                                    |
| --------------- | -------------------------------------------------------------------------------------------------------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `kind`          | Literal['app', 'env-var', 'env-var-path', 'setup', 'aws-credentials', 'calkit-config', 'matlab', 'font'] | no       | 'app'   |                                                                                                                                                                                                                                                                                                                                                                |
| `name`          | str                                                                                                      | yes      |         |                                                                                                                                                                                                                                                                                                                                                                |
| `check_command` | str \| None                                                                                              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `setup_command` | str \| None                                                                                              | no       | null    | Command that sets the requirement up, offered on a terminal and printed as the fix otherwise. For an 'app', it installs it, e.g., 'brew install colima', in place of any installer Calkit has for it. For an 'env-var', it's run before the value is asked for, e.g., 'claude setup-token'. For an 'env-var-path', it's offered when the search finds nothing. |
| `cache_ttl`     | str \| int \| None                                                                                       | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `description`   | str \| None                                                                                              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `default`       | str \| None                                                                                              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |
| `version_spec`  | str \| None                                                                                              | no       | null    | Version specifier an 'app' must satisfy, e.g., '>=2.40'. A string requirement like 'git>=2.40' is shorthand for this.                                                                                                                                                                                                                                          |
| `account_id`    | str \| None                                                                                              | no       | null    | AWS account ID that 'aws-credentials' must be for. Quote it so YAML keeps any leading zeros.                                                                                                                                                                                                                                                                   |
| `profile`       | str \| None                                                                                              | no       | null    | AWS profile 'aws-credentials' are checked with, if not the default.                                                                                                                                                                                                                                                                                            |
| `search_paths`  | str \| list[str] \| None                                                                                 | no       | null    | Glob patterns for where an 'env-var-path' is usually found, which may use `~` and environmental variables, e.g., `~/apps/MyApp_*/MyApp.exe`. Matches are suggested, and the version that sorts highest in a pattern comes first.                                                                                                                               |
| `path`          | str \| list[str] \| None                                                                                 | no       | null    | Font files a 'font' needs installed, by their paths in the project, which may be folders or glob patterns, e.g., `fonts/CharisSIL-*.ttf`, so they can be installed where they're missing. Without one, the font is found by its family 'name'.                                                                                                                 |
| `record`        | bool \| Literal['hash']                                                                                  | no       | False   | What a run records of an 'env-var' or 'env-var-path' value, which is never used to decide whether a stage is out of date: false (default) only that it was set, true the value, or 'hash' its SHA-256, which a short or guessable value can be recovered from. Declare a value that changes outputs as an input instead.                                       |
| `release`       | str \| list[str] \| None                                                                                 | no       | null    | MATLAB release a 'matlab' requirement needs, e.g., 'R2024b', or those it allows, e.g., '>=R2024b,<R2026a' or a list of either, the newest installed of which is used.                                                                                                                                                                                          |
| `products`      | list[str] \| None                                                                                        | no       | null    | MATLAB products, e.g., toolboxes, a 'matlab' requirement needs, as MathWorks names them, e.g., 'Parallel Computing Toolbox'.                                                                                                                                                                                                                                   |
| `notes`         | str \| None                                                                                              | no       | null    |                                                                                                                                                                                                                                                                                                                                                                |

#### `RequirementAttrs`

A requirement's properties, as written under `{name: {...}}`.

`Requirement` is this plus the name; the mapping form supplies the
name as its key instead.

| Parameter       | Type                                                                                                     | Required | Default | Description |
| --------------- | -------------------------------------------------------------------------------------------------------- | -------- | ------- | ----------- |
| `kind`          | Literal['app', 'env-var', 'env-var-path', 'setup', 'aws-credentials', 'calkit-config', 'matlab', 'font'] | no       | 'app'   |             |
| `check_command` | str \| None                                                                                              | no       | null    |             |
| `setup_command` | str \| None                                                                                              | no       | null    |             |
| `cache_ttl`     | str \| int \| None                                                                                       | no       | null    |             |
| `description`   | str \| None                                                                                              | no       | null    |             |
| `default`       | str \| None                                                                                              | no       | null    |             |
| `version_spec`  | str \| None                                                                                              | no       | null    |             |
| `account_id`    | str \| None                                                                                              | no       | null    |             |
| `profile`       | str \| None                                                                                              | no       | null    |             |
| `search_paths`  | str \| list[str] \| None                                                                                 | no       | null    |             |
| `path`          | str \| list[str] \| None                                                                                 | no       | null    |             |
| `record`        | bool \| Literal['hash']                                                                                  | no       | False   |             |
| `release`       | str \| list[str] \| None                                                                                 | no       | null    |             |
| `products`      | list[str] \| None                                                                                        | no       | null    |             |
| `notes`         | str \| None                                                                                              | no       | null    |             |

#### `GoogleSlideOutput`

A file exported from a Google Slides presentation, and which slide it
shows, if only one.

| Parameter           | Type                                     | Required | Default | Description                                                                                                                               |
| ------------------- | ---------------------------------------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `path`              | str                                      | yes      |         | Path to the output file or directory.                                                                                                     |
| `storage`           | Literal['git', 'dvc', 'dvc-zip'] \| None | no       | 'dvc'   | Where to store this output. Use null to leave it untracked.                                                                               |
| `delete_before_run` | bool                                     | no       | True    | Delete this output before the stage runs.                                                                                                 |
| `ignore`            | list[str] \| None                        | no       | null    | Files to leave out of this output directory (neither stored nor hashed), as .gitignore patterns relative to it.                           |
| `slide`             | str \| None                              | no       | null    | ID of the slide it shows, cropped to what's drawn on it, which is the end of the slide's URL after 'slide=id.'; every slide if not given. |

#### `NotebookCellOutput`

A value, figure, or table one of a notebook's cells makes, which
Calkit saves when the pipeline runs the notebook, so the notebook
doesn't have to write it itself.

| Parameter       | Type                                | Required | Default | Description                                                                                                                                                                                                                                                                      |
| --------------- | ----------------------------------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `kind`          | Literal['value', 'figure', 'table'] | yes      |         | What it is: a value, cited by the notebook's path, e.g., \ckvalue{analysis.ipynb}{name}, or a figure or table, saved to 'output_path'.                                                                                                                                           |
| `cell_id`       | str \| None                         | no       | null    | ID of the cell it's saved after, which Jupyter and VS Code keep on the cell as it moves. A value with none is saved after the last cell.                                                                                                                                         |
| `variable_name` | str \| None                         | no       | null    | Name of the variable it's saved from: a value's name, e.g., a number or a dict of them, a figure, e.g., a Matplotlib figure, or a table, e.g., a DataFrame. A figure without one is the image the cell shows, and a table the result it shows, e.g., df.head() on its last line. |
| `output_path`   | str \| None                         | no       | null    | Where a figure or table is saved, in the format its extension says: a figure as PDF, PNG, SVG, or JPEG, and a table as LaTeX (.tex), CSV, Markdown, or JSON.                                                                                                                     |
| `format`        | str \| None                         | no       | null    | Python format spec for a table's numbers, e.g., '.3f'.                                                                                                                                                                                                                           |
| `storage`       | Literal['git', 'dvc'] \| None       | no       | null    | Where to store a figure or table. New figures are set to Git when added.                                                                                                                                                                                                         |

#### `PythonScriptDiffFilter`

A Python script each marked-up document is piped through.

| Parameter     | Type                     | Required | Default | Description                                                                                                                       |
| ------------- | ------------------------ | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `kind`        | Literal['python-script'] | yes      |         | Run a Python script, reading the marked-up document on stdin and writing the result to stdout.                                    |
| `script_path` | str                      | yes      |         | Path to the Python script to run.                                                                                                 |
| `environment` | str \| None              | no       | null    | Environment to run the script in. Defaults to Calkit's own Python, which has only the standard library and Calkit's dependencies. |
| `args`        | list[str]                | no       |         | Arguments passed to the script, each item one argument.                                                                           |

#### `ManualStepOpen`

What a manual step opens.

The app is always named, since the default app for a file differs
between machines, e.g., Illustrator rather than Inkscape for an SVG.

| Parameter | Type        | Required | Default | Description                                 |
| --------- | ----------- | -------- | ------- | ------------------------------------------- |
| `app`     | str         | yes      |         | App to open, e.g., 'Inkscape'.              |
| `path`    | str \| None | no       | null    | File to open in it, e.g., the Inkscape SVG. |

#### `CopyFileToFile`

Copy a single file to a single destination path.

| Parameter | Type                    | Required | Default        | Description                            |
| --------- | ----------------------- | -------- | -------------- | -------------------------------------- |
| `kind`    | Literal['file-to-file'] | no       | 'file-to-file' | Copy one file to one destination path. |
| `src`     | str                     | yes      |                | Path to the file to copy.              |
| `dest`    | str                     | yes      |                | Path to which the file is copied.      |

#### `CopyFileToDir`

Copy a single file into a directory, keeping its name.

| Parameter | Type                   | Required | Default       | Description                                          |
| --------- | ---------------------- | -------- | ------------- | ---------------------------------------------------- |
| `kind`    | Literal['file-to-dir'] | no       | 'file-to-dir' | Copy one file into a destination directory.          |
| `src`     | str                    | yes      |               | Path to the file to copy.                            |
| `dest`    | str                    | yes      |               | Path to the directory into which the file is copied. |

#### `DirToDirMerge`

Copy a directory's contents into another, keeping what's there.

| Parameter | Type                        | Required | Default            | Description                                  |
| --------- | --------------------------- | -------- | ------------------ | -------------------------------------------- |
| `kind`    | Literal['dir-to-dir-merge'] | no       | 'dir-to-dir-merge' | Merge one directory's contents into another. |
| `src`     | str                         | yes      |                    | Path to the directory to copy from.          |
| `dest`    | str                         | yes      |                    | Path to the directory to copy into.          |

#### `DirToDirReplace`

Replace a directory with the contents of another.

| Parameter | Type                          | Required | Default              | Description                                               |
| --------- | ----------------------------- | -------- | -------------------- | --------------------------------------------------------- |
| `kind`    | Literal['dir-to-dir-replace'] | no       | 'dir-to-dir-replace' | Replace the destination directory entirely.               |
| `src`     | str                           | yes      |                      | Path to the directory to copy from.                       |
| `dest`    | str                           | yes      |                      | Path to the directory to replace, which is deleted first. |

#### `MarkdownPdf`

How a Markdown stage's file is built into a PDF.

Pandoc turns it into LaTeX and LaTeX builds the PDF, both in one
environment, e.g., Calkit's LaTeX image, which includes both, so their
versions are pinned with it.

| Parameter       | Type                  | Required | Default | Description                                                                         |
| --------------- | --------------------- | -------- | ------- | ----------------------------------------------------------------------------------- |
| `environment`   | str                   | yes      |         | Environment that runs pandoc and LaTeX.                                             |
| `output_path`   | str \| None           | no       | null    | Where to write the PDF. Defaults to the Markdown file's path with a .pdf extension. |
| `template_path` | str \| None           | no       | null    | Pandoc template for the LaTeX.                                                      |
| `filters`       | list[str]             | no       |         | Pandoc Lua filters, applied in order.                                               |
| `args`          | list[str]             | no       |         | Other pandoc arguments, e.g., '--shift-heading-level-by=-1'.                        |
| `storage`       | Literal['git', 'dvc'] | no       | 'dvc'   | Where to store the PDF.                                                             |

#### `SlideOutput`

A file exported from slides, and which ones it shows.

| Parameter           | Type                                     | Required | Default | Description                                                                                                                                        |
| ------------------- | ---------------------------------------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| `path`              | str                                      | yes      |         | Path to the output file or directory.                                                                                                              |
| `storage`           | Literal['git', 'dvc', 'dvc-zip'] \| None | no       | 'dvc'   | Where to store this output. Use null to leave it untracked.                                                                                        |
| `delete_before_run` | bool                                     | no       | True    | Delete this output before the stage runs.                                                                                                          |
| `ignore`            | list[str] \| None                        | no       | null    | Files to leave out of this output directory (neither stored nor hashed), as .gitignore patterns relative to it.                                    |
| `slide`             | int \| list[int] \| None                 | no       | null    | The slide it shows, numbered from 1 and counting hidden ones, or a list for a PDF of several; every slide if not given, which only a PDF can show. |

#### `RangeIteration`

| Parameter | Type             | Required | Default | Description                                    |
| --------- | ---------------- | -------- | ------- | ---------------------------------------------- |
| `kind`    | Literal['range'] | yes      |         | A range of numbers.                            |
| `start`   | int \| float     | yes      |         | First value in the range, which is included.   |
| `stop`    | int \| float     | yes      |         | Value at which to stop, which is not included. |
| `step`    | int \| float     | no       | 1       | Amount by which to increment each value.       |

#### `DateRangeIteration`

| Parameter       | Type                            | Required | Default   | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| --------------- | ------------------------------- | -------- | --------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `kind`          | Literal['date-range']           | yes      |           | A range of dates, iterated over one period at a time.                                                                                                                                                                                                                                                                                                                                                                                                            |
| `start`         | str \| int \| date              | yes      |           | When the range starts, either a day, e.g., '2024-03-22', or a period, e.g., '2024-03', '2024Q1', or 2024; the first item is the period containing it. It can be an earlier iteration's value, e.g., '{site.start}', for a range per item.                                                                                                                                                                                                                        |
| `stop`          | str \| int \| date              | no       | 'today'   | When the range stops, which is not included, written like 'start'. The default, 'today', runs to the last full day, so an item is added once a new period has one, as are items for a later date when it comes.                                                                                                                                                                                                                                                  |
| `step`          | str                             | no       | '1 month' | The length of each period, e.g., '1 day', '1 week', 'half-month', '1 month', '1 quarter', or '1 year', which names it as it starts, e.g., '2026-11-10', '2026-W46', '2026-11-15', '2026-11', '2026Q4', or '2026'. Half-months start on the 1st and 15th. Multiples are counted from 1970, so '2 months' always start in an odd month.                                                                                                                            |
| `timezone`      | str                             | no       | 'UTC'     | Time zone days start in, e.g., 'America/New_York'.                                                                                                                                                                                                                                                                                                                                                                                                               |
| `state_storage` | Literal['git', 'local'] \| None | no       | null      | Keep a directory for each period that its item depends on, holding the period's window and last full day in 'period.json', so an item whose period is still open reruns daily and once more when it closes. Anything else written there, e.g., a fingerprint of a source's data for the period, reruns the item when it changes. 'git' keeps the directories in '.calkit/date-ranges/<stage>/<period>', 'local' in '.calkit/local/date-ranges/<stage>/<period>'. |

#### `ParameterIteration`

| Parameter   | Type | Required | Default | Description                                                       |
| ----------- | ---- | -------- | ------- | ----------------------------------------------------------------- |
| `parameter` | str  | yes      |         | Name of a project parameter whose list of values to iterate over. |

<!-- AUTO-GENERATED: PIPELINE-STAGE-KINDS:END -->

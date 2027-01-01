# Calkit Buildkite example

<!-- TODO: needs human review -->

**This is a design example.**
The Buildkite stage kind and the commands for it don't exist yet.

This project writes a paper on Overleaf from long runs of a wave solver.
The solver lives in its own repo,
[calkit/example-buildkite-sim](https://github.com/calkit/example-buildkite-sim),
with a Buildkite pipeline whose long runs also serve as its regression
tests:

```yaml
steps:
  - label: "Long run, high resolution"
    key: longrun-high
    command: >
      julia --project=. run.jl --resolution 512 --steps 20000
      --out output/longrun-high
    artifact_paths: "output/longrun-high/*"
    agents:
      queue: gpu
```

Without this project,
getting a figure into the paper means finding the build in Buildkite,
downloading its artifacts,
plotting them,
and uploading the figure to Overleaf,
each time anything changes.
Nothing records which build or commit the figure came from.

Here, the pipeline, the plots, and the paper are connected:
`calkit run` gets the runs from Buildkite and makes the figures,
`calkit overleaf sync` puts them in the paper,
and each figure traces back to the build and solver commit behind it.

## How it was created

```sh
calkit new project example-buildkite --title "Calkit Buildkite example"
calkit import buildkite-pipeline https://buildkite.com/calkit/wave-sim-longruns
```

`calkit import buildkite-pipeline` asks for a Buildkite token the first time
and keeps it in the system keychain.
Then it lists the steps and artifacts of the pipeline's latest passed build,
asks which to use and where to put them,
and adds a stage pinned to that build's commit.
Without prompts, that's:

```sh
calkit import buildkite-pipeline \
    https://buildkite.com/calkit/wave-sim-longruns \
    --name sim-longruns \
    --artifact "longrun-low:output/longrun-low/*=data/sims/longrun-low" \
    --artifact "longrun-high:output/longrun-high/*=data/sims/longrun-high"
```

Then the plots and the paper:

```sh
calkit new julia-env \
    --name plotting \
    --path envs/plotting/Project.toml \
    --julia 1.11 \
    CairoMakie DelimitedFiles
calkit new julia-script-stage \
    --name plot \
    --environment plotting \
    --script-path scripts/plot.jl \
    --input data/sims \
    --output figures/energy.pdf \
    --output figures/state.pdf
calkit overleaf import https://www.overleaf.com/project/<project-id> paper \
    --push-only
```

`--push-only` pushed the paper, written here, to the empty Overleaf project,
rather than pulling Overleaf's template down.

## Running it

```sh
calkit run
calkit overleaf sync
```

`calkit run` finds the passed build of `wave-sim-longruns` at the pinned
commit,
or creates one if there isn't one,
and downloads the two steps' artifacts to `data/sims`.
Then it plots the figures and builds the paper.

The download is checked against the checksums Buildkite recorded,
and saved to the project's storage,
since Buildkite deletes old artifacts.
Collaborators get it with `calkit pull`,
without needing Buildkite access.
Logs and anything else Calkit keeps about the build go in
`.calkit/local/buildkite`, which isn't committed.
Interrupting `calkit run` doesn't cancel the build:
running it again picks it back up.

## Tracing a figure

With `\usepackage[links]{calkit}`,
each figure in the PDF links to its page on Calkit,
which shows the script that plotted it,
the data it read,
and the Buildkite build that made the data,
with the build's steps, logs, and solver commit.
`dvc.lock` records the same,
so `calkit status` knows when any of it changes.

## Changing things

- **A figure:** edit `scripts/plot.jl`, then `calkit run` and
  `calkit overleaf sync`.
  Buildkite isn't involved.
- **New solver code on `main`:**
  `calkit sync import sim-longruns` moves the pin to the latest commit,
  and the next `calkit run` uses a passed build there,
  e.g., one from the solver's own CI,
  or creates one.
- **Trying a solver change:** push it to a branch of the solver's repo,
  then
  `calkit sync import sim-longruns --git-ref my-branch` and `calkit run`.
  Calkit creates a build of that branch,
  and the figures in the paper update from it.

## Running steps here

```sh
calkit run --mock-buildkite
```

runs the steps on this machine instead of on Buildkite,
e.g., when you're logged in to the cluster the agents run on,
in a clone of the solver's repo at the pinned commit.
Steps that ask for Slurm resources,
e.g., `slurm_gpus`,
are submitted to Slurm with those options.
Like `--mock-scheduler`,
the run is recorded as one that didn't happen on Buildkite,
so its results aren't taken for a build's.

## Connecting your own Overleaf project

1. Create a blank project on Overleaf.
2. Replace the URL under `overleaf_sync` in `calkit.yaml` with its URL.
3. Run:

   ```sh
   calkit overleaf sync
   ```

The first sync signs you in to Overleaf if needed,
sees that the Overleaf project only has Overleaf's template,
and offers to replace it with `paper`.
After that, text edited on either side syncs both ways,
and figures are pushed whenever they change.

## Starting a project from this example

```sh
calkit new project my-project --from calkit/calkit/examples/buildkite
```

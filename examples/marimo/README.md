<!-- TODO: needs human review -->

# marimo notebooks to LaTeX paper example

A project split the way a study often is:
one [marimo](https://marimo.io) notebook processes the data,
another makes the figures,
and a LaTeX paper cites what they produce by name,
so nothing is copied into it by hand.

- `notebooks/process.py` fits Newton's law of cooling to
  `data/cooling.csv`, defines values like `cooling_rate`,
  and writes the processed data to `results/cooling.csv`.
- `notebooks/figures.py` reads `results/cooling.csv` and defines two
  figures and a table.
- `paper/main.tex` loads `calkit.sty` and cites them, e.g.,
  `\ckvalue[.4f]{notebooks/process.py}{cooling_rate}`,
  `\ckfigure{figures/cooling.pdf}`, and `\cktable{tables/checkpoints.tex}`.

The stages in `calkit.yaml` say which variables each notebook saves,
and each notebook runs in the environment its own script block declares,
locked in the `.lock` file beside it.
Run the pipeline with:

```sh
calkit run
```

Change the data or a calculation, run it again,
and only what's affected reruns, ending with a rebuilt paper.

## Starting a project from this example

```sh
calkit new project my-project \
    --from https://github.com/calkit/calkit/examples/marimo
```

<!-- TODO: needs human review -->

## Working on the notebooks

You need [uv](https://docs.astral.sh/uv/) and
[Calkit](https://docs.calkit.org/installation/).
From the project's root folder,
since the notebooks read and write paths relative to it, run:

```sh
uvx marimo edit --sandbox notebooks/process.py
```

`--sandbox` runs the notebook in the environment its script block declares,
synced from the `.lock` file beside it,
which is the same environment the pipeline runs it in,
since its stage names no environment from `calkit.yaml`.
For a stage that does, e.g., `py`, use
`calkit xenv -n py -- marimo edit notebooks/process.py` instead.
A package you add in marimo is added to the block too.
Open `notebooks/figures.py` the same way in another terminal.
It reads `results/cooling.csv`, which `process.py` writes,
and which is committed, so it opens without running anything first.

What marimo shows is your session; the paper only changes when the pipeline
runs. After saving a notebook, run:

```sh
calkit run
```

which reruns the notebooks whose code or inputs changed,
saves what they define for the paper,
and rebuilds `paper/main.pdf`.

To save another value, figure, or table, define it in a variable and add it
to the notebook's stage, e.g.:

```sh
calkit nb add-output notebooks/process.py value -v my_value
```

## Writing on Overleaf

Link the `paper` folder to a new Overleaf project, which pushes the paper,
`calkit.sty`, and what it cites there:

```sh
calkit overleaf link paper --new
```

Then, after changing a notebook, rerun the pipeline and sync with:

```sh
calkit run --overleaf
```

which pulls edits from Overleaf first,
so coauthors can write while the results stay up to date.
To do this from a notebook with a button instead, add `calkit-marimo` to it;
see [the tutorial](https://docs.calkit.org/tutorials/marimo-overleaf/).

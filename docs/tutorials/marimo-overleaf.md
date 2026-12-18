<!-- TODO: needs human review -->

# From a marimo notebook to a paper on Overleaf

You work out a result in a [marimo](https://marimo.io) notebook,
and the paper you're writing with your coauthors lives on
[Overleaf](https://overleaf.com).
Usually, getting a number from one to the other means copying it by hand,
and doing it again every time the calculation changes,
hoping you don't miss one.

In this tutorial, the paper cites the notebook's values, figures, and
tables by name instead,
e.g., `\ckvalue{analysis.py}{k}`,
and a button in the notebook reruns the pipeline and syncs the results to
Overleaf.
Change a calculation, select the button,
and the paper on Overleaf shows the new results.

## What you need

- Calkit installed on your machine. See [installation](../installation.md).
- [uv](https://docs.astral.sh/uv/), which runs the notebook in its own
  environment.
- A Calkit project. To start one, run `calkit new project my-project` and
  `cd` into it.
- An Overleaf project for the paper, and Calkit
  [connected to Overleaf](../overleaf.md#connecting-to-overleaf).

## Step 1: Write the notebook

Start marimo in sandbox mode,
so the notebook keeps what it needs in a block at its top:

```sh
uvx marimo edit --sandbox analysis.py
```

Add cells that fit a decay rate, plot it, and tabulate it:

```python
import marimo as mo
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
```

```python
t = np.linspace(0, 10, 50)
y = 2.0 * np.exp(-0.31 * t)
k = -np.polyfit(t, np.log(y), 1)[0]
half_life = np.log(2) / k
```

```python
fig, ax = plt.subplots(figsize=(4, 3))
ax.plot(t, y, "o")
ax.set_xlabel("Time (s)")
ax.set_ylabel("Concentration")
fig
```

```python
summary = pd.DataFrame(
    {"Quantity": ["Rate", "Half-life"], "Value": [k, half_life]}
)
summary
```

marimo adds what the notebook imports to its block,
which looks like this:

```python
# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "marimo",
#     "matplotlib",
#     "numpy",
#     "pandas",
# ]
# ///
```

If it has no `requires-python` line, add one,
since Calkit locks the environment for that range of Python versions.

## Step 2: Add the notebook to the pipeline

```sh
calkit xr analysis.py
```

This adds a `marimo-notebook` stage to `calkit.yaml` and runs it.
Since the notebook declares its own environment,
the stage runs it in that one,
locked in `analysis.py.lock` beside it,
so commit both files.

## Step 3: Choose what the paper uses

marimo defines each variable in one cell,
so a value, figure, or table is named by its variable:

```sh
calkit nb add-output analysis.py value -v k -v half_life
calkit nb add-output analysis.py figure -v fig -o figures/decay.pdf
calkit nb add-output analysis.py table -v summary -o tables/summary.tex --format .3g
```

Each prints how to cite what it saves, e.g.,
`\ckvalue{analysis.py}{k}`.
They're now part of the stage in `calkit.yaml`:

```yaml
pipeline:
  stages:
    analysis:
      kind: marimo-notebook
      notebook_path: analysis.py
      cell_outputs:
        - kind: value
          variable_name: k
        - kind: value
          variable_name: half_life
        - kind: figure
          variable_name: fig
          output_path: figures/decay.pdf
          storage: git
        - kind: table
          variable_name: summary
          output_path: tables/summary.tex
          format: .3g
```

Run the pipeline to save them:

```sh
calkit run
```

## Step 4: Link the paper to Overleaf

Import the Overleaf project into a folder of the Calkit project,
e.g., `paper`:

```sh
calkit overleaf import https://www.overleaf.com/project/{your project ID} paper
```

This adds a stage that builds the paper,
after the notebook's, whenever what it shows changes.
See [Overleaf integration](../overleaf.md) for more.

## Step 5: Cite the notebook in the paper

On Overleaf, or in `paper/main.tex` on your machine,
load the `calkit` package and cite what the notebook saves:

```latex
\usepackage{calkit}
...
The concentration decays at a rate of
\ckvalue[.3f]{analysis.py}{k}~\unit{\per\second},
i.e., with a half-life of \ckvalue[.2r]{analysis.py}{half_life}~\unit{\second}.

\begin{figure}
  \centering
  \ckfigure[width=0.6\textwidth]{figures/decay.pdf}
  \caption{Decay over time.}
\end{figure}

\begin{table}
  \centering
  \cktable{tables/summary.tex}
  \caption{Fitted quantities.}
\end{table}
```

The format in brackets, e.g., `.3f` for three decimal places,
is applied when the document compiles,
so it can be changed on Overleaf without rerunning anything.
See [including project components](../latex.md#including-project-components)
for the formats and options.

## Step 6: Run and sync

```sh
calkit run --overleaf
```

This pulls edits from Overleaf,
runs what's out of date, e.g., the notebook after a change,
then pushes the results to Overleaf, along with `calkit.sty`,
which the paper needs to compile there.
Anything cited on Overleaf before a sync brings it in prints as **??**.

## Step 7: Run and sync from the notebook

Rather than switching to a terminal,
add a button to the notebook.
Add `calkit-marimo` to its environment,
which depends only on marimo and runs the `calkit` on your machine:

```sh
uv add --script analysis.py calkit-marimo
```

Restart the notebook so marimo installs it,
then add two cells:

```python
import calkit_marimo as ckm

run = ckm.run_button(overleaf=True)
run
```

```python
ckm.run_pipeline(run, overleaf=True)
```

Now change something,
e.g., the rate in `y = 2.0 * np.exp(-0.31 * t)`,
and select **Run pipeline and sync Overleaf**.
The second cell shows the pipeline's output as it runs,
then what the notebook saves,
with each value and how to cite it.
Recompile on Overleaf, and the paper shows the new rate,
half-life, figure, and table.

The pipeline runs the notebook again in a process of its own,
rather than taking values from the open session,
so what the paper shows always comes from a pipeline run,
which anyone can reproduce with `calkit run`.
When the pipeline runs the notebook, the button isn't selected,
so the notebook doesn't run the pipeline from inside itself.

## Step 8: Save

The sync commits what it brought in from Overleaf.
To commit and push the rest,
e.g., the notebook and what the pipeline saved:

```sh
calkit save -am "Update decay fit"
```

## Next steps

- [Working with notebooks](../notebooks.md#marimo-notebooks) covers
  marimo notebook stages in more detail.
- [Overleaf integration](../overleaf.md) covers what gets synced, and how to
  sync without committing.

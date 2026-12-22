# Using a Jupyter Notebook as a reproducible pipeline

Jupyter Notebooks are great tools for exploration and prototyping,
but they can be troublesome if relied upon to produce permanent
artifacts like figures, datasets, or machine learning models.
Their strength for ad hoc work is their weakness for "production" work,
namely that their cells can be executed in any order,
and they can be difficult to use with Git,
hindering their reproducibility.
Furthermore, expensive cells may inspire home grown caches that
can be cumbersome to invalidate or share between collaborators.

It's typically recommended to move anything important or production-ready
out of notebooks and into modules and/or scripts so they can be easily
version-controlled and run as part of a reproducible pipeline.
However, Calkit includes a Jupyter
cell magic
to help "productionize" notebook cells as DVC pipeline stages without
needing to cut/paste anything.

This enables a workflow like:

1. Prototype a cell by running whatever commands make sense.
2. Convert cells that are working and valuable into pipeline
   stages, and delete anything else.

In the process of making notebook cells into pipeline stages,
we will need to be explicit about what variables our
cells depend on and which are outputs,
since the cells will be executed outside of out Jupyter kernel in a
separate process.
Those processes won't have access to any state that isn't declared as
a dependency or created by the code itself,
thereby negating some of the state management traps
one can run into if running cells out of order,
changing cells but forgetting to rerun them, etc.

At the end of this process we should be left with a notebook that runs
very quickly after it's been run once,
and all of our important outputs will be cached and pushed to the hub,
but kept out of our Git repo.
Our collaborators will be able to pull everything and similarly
run the notebook very quickly on the first go,
and if/when cells are changed,
DVC will only rerun what is necessary to rerun.

Side note:
We should also be using [`nbstripout`](https://github.com/kynan/nbstripout)
to strip notebook outputs before we commit to the repo,
since the important ones will be produced as part of the pipeline
and cached with DVC.

Now let's work through an example.
First, we'll write a cell to simulate fetching a dataset.
To simulate this being an expensive call,
e.g., if we had to query a database,
we'll use a call to `time.sleep`.

```python
import pandas as pd
import time

time.sleep(10)

df = pd.DataFrame({"col1": range(1000)})
df.describe()
```

In order to convert this cell into a pipeline stage,
we'll need to load the Calkit magics in our notebook.
This only needs to be run once, so it can be at the very top:

```python
%load_ext calkit.magics
```

Next we simply call the `%%stage` magic with the appropriate arguments to
convert the cell into a pipeline stage and run it externally with DVC:

```python
%%stage --name get-data --environment main --out df

import pandas as pd
import time

time.sleep(10)

df = pd.DataFrame({"col1": range(1000)})
df.describe()
```

In the magic call, we gave the stage a name,
specified the environment in which it should run,
and declared an output `df`.
When we run the cell, we'll see it takes at least 10 seconds the first time,
but if we run it a second time,
it will be much faster, since our output is being fetched from the DVC cache.
If we run `calkit status`, we can see we have some new data to commit and
push to the DVC remote.
If we do that, anyone else who clones this project will be able to
pull in the cache, and the cell will run quickly for them.

## Saving outputs in different formats

By default, our output variables will be pickled,
which is not the most portable format.
Let's instead save our DataFrame to Parquet format.
To do this, all we need to do is adjust the `--out` value to add the format
and DataFrame library
(Calkit currently supports both Pandas and Polars DataFrames.)
So change the call to the magic to be:

```python
%%stage --name get-data --environment main --out df:parquet:pandas
```

## Using the output of one cell as a dependency in another

Let's imagine that now we want to create a visualization of our data.
Just like if we were creating a typical DVC stage in a `dvc.yaml` file,
we can declare a cell to depend on the output of another cell with the
`--dep` command.
For example:

```python
%%stage --name plot --environment main --dep get-data:df:parquet:pandas --out fig

fig = df.plot(backend="plotly")
fig
```

In this case, we need to specify what DataFrame library to use to read in
this dependency.
Here we tell Calkit that it's a Parquet file to be read with Pandas.
Calkit will ensure this dependency is loaded into memory before running the
cell as part of the pipeline.

## Declaring an output as a figure saved to a different path

In the cell above we end up pickling `fig` into the DVC cache,
which is fine if we only ever want to view the figure through the notebook
interface,
but what if we want to declare this as a figure and, e.g.,
use it in a publication?
We can add a line that saves the figure and declare an additional output path
and metadata like (note this requires `plotly` and `kaleido` to be installed):

```python
%%stage \
   --name plot \
   --environment main \
   --dep get-data:df:parquet:pandas \
   --out fig \
   --out-path figures/plot.png \
   --out-type figure \
   --out-title "A plot of the data" \
   --out-desc "This is a plot of the data."

import os

os.makedirs("figures", exist_ok=True)

fig = df.plot(backend="plotly")
fig.write_image("figures/plot.png")
fig
```

If we call `calkit list figures`, we'll see our figure,
and after pushing to the hub, we'll be able to see it there as well.

Note that we could also go back and add `--out-type=dataset` to the
`get-data` cell,
which will similarly add that dataset to our project metadata
for searchability and reuse.

<!-- TODO: needs human review -->

Once the notebook is part of the project pipeline,
there's also a way to save a figure from a cell without
writing any code to save it;
see [saving cell outputs](#saving-cell-outputs-without-extra-code) below.

## Running the pipeline outside the notebook

<!-- TODO: needs human review -->

To incorporate the notebook into the project pipeline,
e.g., if it's called `notebook.ipynb`,
the quickest way is to call:

```sh
calkit xr notebook.ipynb
```

<!-- TODO: needs human review -->

This runs the notebook and, if it succeeds, adds a stage for it to
`calkit.yaml`,
detecting the packages it imports and creating an environment if necessary.
To use an existing environment, e.g., `main`,
add `-e main`, or use `calkit new jupyter-notebook-stage`.
Either way, the result in `calkit.yaml` looks something like:

```yaml
# In calkit.yaml
environments:
  main:
    kind: uv
    path: pyproject.toml
pipeline:
  stages:
    run-notebook:
      kind: jupyter-notebook
      notebook_path: notebook.ipynb
      environment: main
      html_storage: dvc
```

Executing `calkit run` will then execute the notebook,
and any cached cell stages will not be rerun,
but their outputs will make there way back into the notebook.
Lastly, an HTML version of the notebook will be exported and versioned
with DVC (though the storage location is configurable).

<!-- TODO: needs human review -->

## Saving cell outputs without extra code

Now that the notebook runs as a pipeline stage,
Calkit can save a figure, table, or value a cell makes
each time the stage runs,
so the cell doesn't need any code to write it to a file.
In VS Code or JupyterLab,
click **Save as Calkit Output** in the cell's toolbar,
or from the command line, call `calkit nb add-output`
with the cell's ID, e.g.:

```sh
calkit nb add-output notebook.ipynb figure --cell-id 8b77d0aa \
    --variable-name fig --output-path figures/plot.png
```

<!-- TODO: needs human review -->

This adds the output to the stage's `cell_outputs` in `calkit.yaml`:

```yaml
pipeline:
  stages:
    run-notebook:
      kind: jupyter-notebook
      notebook_path: notebook.ipynb
      environment: main
      html_storage: dvc
      cell_outputs:
        - kind: figure
          cell_id: 8b77d0aa
          variable_name: fig
          output_path: figures/plot.png
```

<!-- TODO: needs human review -->

The next `calkit run` saves `figures/plot.png` from that cell.
Saving a Plotly figure as an image still requires `kaleido`
to be installed.
See [notebooks](../notebooks.md) for more on the kinds of outputs
that can be saved and how to use them in documents.

## Further exploration

If you'd like to try this out or explore further,
you can view this project up on
[GitHub](https://github.com/calkit/example-notebook-pipeline)
or the [hub](https://calkit.io/calkit/example-notebook-pipeline).

<!-- TODO: needs human review -->

# Calkit for marimo

Buttons for running a [Calkit](https://calkit.org) project's pipeline,
and syncing it with Overleaf, from inside a
[marimo](https://marimo.io) notebook.

It depends only on marimo,
since it goes in the notebook's environment,
and calls the `calkit` command installed on the machine,
so Calkit and its dependencies stay out of the notebook's environment.

```sh
uv add --script analysis.py calkit-marimo
```

```python
import calkit_marimo as ckm

run = ckm.run_button(overleaf=True)
run
```

```python
ckm.run_pipeline(run, overleaf=True)
```

See [marimo notebooks](https://docs.calkit.org/notebooks/#marimo-notebooks)
in the Calkit docs.

## Releasing

Publish a GitHub release tagged `marimo-ext/v<version>`,
e.g., `marimo-ext/v0.1.0`,
which `.github/workflows/publish-marimo-ext.yml` builds with that version
and publishes to PyPI.

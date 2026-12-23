# Calkit

<!-- calkit google-drawings-export https://docs.google.com/drawings/d/1LmBxKUJ0cx287aHFu-HwoDaEQai9O4zjuX9clDx-uI4/edit -->

![Calkit connected to Overleaf](img/calkit-overleaf.png)

Calkit connects calculations to documents, and to collaborators.

Are you tired of copying and pasting figures and results from Jupyter
Notebooks into Overleaf, worrying if you missed anything?
Do you want to do analysis and writing in a GitHub repo but your
collaborators prefer writing in Microsoft Word or Google Docs?
Want to reproduce a figure from an old slide deck but lost
track of how it was made?

Calkit allows you to connect calculations or computations done
all kinds of environments and programming languages
to many different document formats,
assembling them into a
[_single-button reproducible_](https://doi.org/10.1190/1.1822162) pipeline.
Every figure, table, and value is traceable back to its origin,
making it possible to precisely verify correctness and freshness.
This is particularly helpful when working with AI coding agents,
who will happily produce outputs
[without showing how they did it](https://petebachant.me/ai-agent-repro/).

Unlike literate programming tools that keep code and prose together in
the same file, Calkit allows them to be separate but connected;
modular, not siloed.

Head over to [calkit.io](https://calkit.io) and/or install the CLI to get
started.

macOS/Linux:

```sh
curl -LsSf install.calkit.org | sh
```

Windows:

```powershell
powershell -ExecutionPolicy ByPass -c "irm install-ps1.calkit.org | iex"
```

For more information and options, see the
[installation documentation](installation.md).

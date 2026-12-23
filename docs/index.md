# Home

Calkit keeps your calculations connected to your documents and collaborators.

Are you tired of copying and pasting figures and results from Jupyter
Notebooks into Overleaf, worrying if you missed anything?
Do you want to do the analysis and writing in a GitHub repo but your
collaborators prefer writing in Microsoft Word?
Want to reproduce a figure from an old slide deck but lost
track of how it was made?

Calkit allows you to connect calculations or computations done
in any programming language to many different document formats,
assembling them into a
[_single-button reproducible_](https://doi.org/10.1190/1.1822162) pipeline.
Every figure, table, and value is traceable back to its origin,
making it possible to precisely verify correctness and freshness.
This is particularly helpful when working with AI coding agents,
who will happily produce outputs
[without showing how they did it](https://petebachant.me/ai-agent-repro/).

Instead of jamming your analysis and writing into the same file a la
_literate programming_, keep them separate but connected, i.e.,
modular, not siloed, and let each tool be the best at what
it's made for.

Writing tools aren't usually the best place to be doing
computational work,
and collaborators who contribute only to the writing sometime don't need
to see source code.
Typical workflows involve siloing the writing from the analysis,
as if it's done in phases, and once the figures are done they
don't need to be returned to again.
This assumption leads to pain down the road.
Head this off at the pass by allowing the writing to happen in a separate
context, but without disconnecting it from the calculations.

Instead of manually uploading figures and copy/pasting numbers
from your laptop or HPC cluster
into Overleaf every time they change,
plug them into a Calkit project and you'll always know if
things are up-to-date,
easily rebuilding and syncing on demand.
In other words, make your research
[_single-button reproducible_](https://doi.org/10.1190/1.1822162).

Since Calkit integrates many different tools and platforms
used throughout the research lifecycle,
team members of all kinds and levels of
expertise can contribute effectively
through the command line interface (CLI),
Overleaf, Microsoft Word, Google Docs,
or the [Calkit Hub](https://calkit.io) without silos.
AI coding agents become more trustworthy collaborators
as they build inside the same framework and tools,
improving the ability to understand, verify, and validate their work.

Head over to [calkit.io](https://calkit.io) or install the CLI to get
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

# Making an Overleaf project single-button reproducible and ready for coding agents

Overleaf is a useful tool for collaborating on LaTeX documents,
but these documents often contain components created elsewhere, e.g.,
figures, tables, and values calculated in scripts or notebooks on a
local laptop.
One way to get those components into Overleaf is to manually upload them.
However, this can cause multiple problems:

- After time has passed, e.g., waiting for a journal article review,
  the way in which a figure was created may be forgotten, or the script
  used to generate it no longer reproduces the figure the same way.
- The paper may contain incorrect (stale) results because an update to the
  analysis was not propagated all the way through.
  The friction caused by manual data transfer also increases the amount
  of time it takes to do one iteration cycle, inhibiting the desire
  to improve the work through more iterations.

In this tutorial you'll learn how to solve and prevent
these problems by directly connecting all of your paper's components
back to the code and data that produced them, so they can be
reproduced and/or synced with a single button.
You'll also be able to clearly see if any are out of date,
regenerating if so.
Lastly, you'll learn how to work on the entire project--literature review,
data collection, analysis
and writing--locally with AI coding agents,
without losing the ability to write and collaborate on Overleaf.
You'll gain full control and understanding of all of the information
in your research project, where each part lives, how they relate,
and how to quickly evolve and improve the entire system.

<!-- TODO: needs human review -->

By the end, every figure, table, and number in the paper will be connected
to the code and data that make it.
Along the way you'll find and fix the mistakes left in the paper:
a number updated in one place but not another, a method the text describes
inaccurately, and two references that don't check out.
Finding them is verification, i.e., checking that the paper says what the
analysis did.
Whether the analysis is the right one, i.e., validation, is out of scope.

<!-- calkit google-drawings-export https://docs.google.com/drawings/d/1LmBxKUJ0cx287aHFu-HwoDaEQai9O4zjuX9clDx-uI4/edit -->

![Overleaf diagram](img/overleaf-connection-diagram.png)

<!--
First pass, written ahead of the features it describes; see the PR for
what's built. Screenshot placeholders name the file to drop into
img/overleaf-paper/.
-->

<!-- TODO: needs human review: the whole page, rewritten for the
laptop-first flow -->

## Setup

To follow this tutorial you'll need:

- An [Overleaf](https://overleaf.com) account.
  A free one works, without Overleaf's Git integration.
- A [GitHub](https://github.com) account, where the project's code
  and text files are stored.
- An account on [calkit.io](https://calkit.io), which serves as a bridge
  between GitHub and Overleaf and provides storage for our figures
  and compiled documents.
- [VS Code](https://code.visualstudio.com) with the
  [Calkit extension](https://marketplace.visualstudio.com/items?itemName=calkit.calkit-vscode). Other VS Code-derived editors that use the same extension
  ecosystem are also compatible.
- The [Calkit browser extension](../browser-ext/index.md), signed in.
- PowerPoint, or [LibreOffice](https://www.libreoffice.org), which we'll
  use to edit a diagram in the paper.
- Calkit, installed as below.
- Optionally, for adding something new, an AI agent with Calkit's skills,
  e.g.,
  [Claude Code](https://claude.com/claude-code) with the
  [Calkit plugin](../ai-tools.md#step-2-install-calkit-skills-globally).

To install Calkit, run this in a terminal on macOS or Linux:

```sh
curl -LsSf install.calkit.org | sh
```

or this in PowerShell on Windows:

```powershell
powershell -ExecutionPolicy ByPass -c "irm install-ps1.calkit.org | iex"
```

This also lets the browser extension ask Calkit on your laptop to do
things, e.g., run a notebook, while you're on Overleaf. It talks to your
laptop directly, not through calkit.io.

On macOS, if Git isn't installed yet, a dialog opens to install Apple's
Command Line Tools, which include it: click **Install**.
Open a new terminal afterwards, so it finds `calkit`.
Then, in the browser extension's options, click **Connect** under
**This machine**, and allow it in the browser's prompt.

<!-- TODO: Enable the browser link in Chrome? -->

## Get the starter files

<!-- TODO: create the workshop/caltech-2026 release with both ZIP files from
training/caltech-2026; until then these links and Open in Overleaf fail -->

The tutorial starts from a small paper and its analysis in two
separate ZIP files:

- [`starter-paper.zip`](https://github.com/calkit/calkit/releases/download/workshop/caltech-2026/starter-paper.zip),
  the Overleaf project: a short paper about how fast a
  dye fades in solution at different temperatures.
- [`starter-analysis.zip`](https://github.com/calkit/calkit/releases/download/workshop/caltech-2026/starter-analysis.zip),
  the analysis as it might be on your laptop: a
  folder of notebooks and a script, with a `figures` folder they save into,
  and next to it, the folder the spectrophotometer exported the
  measurements to.

<!-- TODO: needs human review -->

[Open the starter paper in Overleaf](https://www.overleaf.com/docs?snip_uri=https%3A%2F%2Fgithub.com%2Fcalkit%2Fcalkit%2Freleases%2Fdownload%2Fworkshop%2Fcaltech-2026%2Fstarter-paper.zip&engine=pdflatex&main_document=main.tex),
which makes a new project from it, so click it once.
Or, on Overleaf, click **New Project**, then **Upload Project**, and select
`starter-paper.zip`.
Unzip `starter-analysis.zip` in a folder that isn't synced, e.g., by iCloud
or OneDrive, such as `~/calkit`.

The analysis folder has:

- `fit_rates.ipynb`, which fits an exponential decay to the absorbance
  measured at each temperature, saves `figures/decay.png`, prints the
  rate constants, and saves them to `results/rates.csv`.
- `plot_spectra.py`, which plots the absorbance spectrum at the start of
  each run, saves `figures/spectra.png`, and saves the peak wavelength to
  `results/spectra.json`.
- `arrhenius.ipynb`, which fits the rate constants against temperature to
  get the activation energy. It reads the rate constants `fit_rates.ipynb`
  saves, so it has to run after it, and the temperature log from the
  spectrophotometer's folder, outside `dye-fading`.
- `figures`, with every figure as it was last saved, and the setup diagram,
  drawn in PowerPoint in `figures/setup-diagram.pptx`.

There's no environment file, nothing records which notebook makes which
figure, and nothing says which order to run them in. The paper on Overleaf
has copies of the figures from the last time someone uploaded the folder,
a PDF of the setup diagram exported from PowerPoint by hand, and the rate
constant at 25 °C typed into the text.

<!-- Screenshot: img/overleaf-paper/starter-paper.png
The starter paper on Overleaf, with the diagram, the plots, and typed
numbers. -->

## Connect the paper to the analysis

<!-- TODO: needs human review -->

<!-- TODO: When we connect to an analysis project, it should probably
be stored in Overleaf in _calkit.
However, some users might have multiple analysis projects,
and some Overleaf projects could be imported into multiple Calkit projects.
We should make sure the information lives in the "fragment" project,
i.e., if one only had the Overleaf repo, they should be able to run
`calkit overleaf sync` in there, maybe even `calkit run`, which would run
all attached Calkit projects.
I have a feeling some users will find it weird to import an Overleaf
project into their analysis, and might prefer a more remote feeling
approach, where it's not integrated, but linked.
This means relationship info needs to live in both places.
For this tutorial, however, having the Overleaf paper inside the
analysis is helpful since it enables offline editing,
though two separate repos on the same machine could also be synced,
run, etc.
-->

On Overleaf, open the starter paper and click the Calkit button in the
corner, then **Make this paper reproducible**.
Click **Select analysis folder** and select the `dye-fading` folder,
check the title, and click **Create project**.
If Calkit doesn't have access to Overleaf yet, it asks you to connect it
first: without Overleaf Premium, click **Connect with Overleaf login**.

Calkit on your laptop makes the folder a Calkit project, with a copy of it
on GitHub and a page on calkit.io, without moving or changing your files.
It brings the paper into a `paper` folder in the project, which stays
connected to Overleaf: you keep writing there, and syncing works in
both directions.

## Connect the components

After the project is connected,
you'll see lots of warnings on Overleaf for components
with no defined origin.
Hover over the spectra plot and you'll see a popup offering to
define its origin.
Calkit scans through the files and sees that the
`plot_spectra.py`
script
saves that file, so it offers to define that as its pipeline stage.
After you click **Confirm**, then **Add to pipeline**,
a virtual Python environment is detected and created,
the script is run, and the two halves of the project are synced.
From that point forward, if the script, its environment, or any of
its input data change,
it will show up as stale and needing a rebuild, both on Overleaf and
with the Calkit CLI.

Repeat the process for the rest of the components flagged as having
no defined origin.
Some of them will have come from a notebook.
They can be attached from the popups or from the components list
in the sidebar.

### The numbers: find the odd one out

<!-- TODO: needs human review -->

The paper's numbers were typed in by hand.
The ones that look calculated are listed in the Calkit sidebar as typed
numbers, each waiting to be connected to the result it came from.
Hover over one, e.g., the rate constant at 25 °C, and its card shows where
the analysis has the same number: `fit_rates.ipynb` printed it.
Link it from the card, and the typed number is replaced with a `\ckvalue`
command, so the paper shows whatever the notebook last calculated.
Do the same for the activation energy in the abstract, which
`arrhenius.ipynb` printed.

One number is left with no match: the activation energy in the results,
50.1 kJ/mol.
Nothing in the analysis calculates 50.1.
Read the sentence it's in, then the abstract: both describe the same
quantity, but the abstract says 52.3.
Someone updated the abstract after the analysis changed, and forgot the
results.
The card lists the nearest results, in case the number is an outdated copy,
and the value the abstract now shows is among them.
Click **Link** next to it.
Both places now show the same value, and always will, with the number that
was typed kept in a comment beside it.

Going through the list of typed numbers like this, and connecting each to
what calculates it, is how the ones nothing calculates stand out.

The number is right now, but is its sentence?
It says the fit used each run's setpoint temperature.
Hover over the value and click **View code** to read the notebook at the
cell that calculates it, without leaving the paper.
The fit uses the temperatures measured in the log, not the setpoints, which
is the change to the analysis that moved the number.
No tool corrects a sentence for you, so fix it in the text.

<!-- Screenshot: img/overleaf-paper/components.png
The Calkit sidebar listing the figures and numbers, with the spectra plot
and the diagram marked red. -->

<!-- TODO: the spectra plot now gets a suggestion, so nothing is left red
for this route; show it for a figure with no suggestion, or drop it.

The spectra plot is still red. Hover over its `\includegraphics` line and,
under **Define origin**, click **Script**, then select `plot_spectra.py`
from your project's scripts and notebooks, and click **Add to pipeline**.
Calkit on your laptop does the rest: it records the script the same way
`xr` did, runs it, saves the project, and syncs the paper, while the card
on Overleaf shows how it's going.

Screenshot: img/overleaf-paper/define-origin-script.png
Defining the spectra plot's origin by picking plot_spectra.py.
-->

### The diagram: drawn in PowerPoint

<!-- TODO: needs human review -->

The setup diagram is drawn in `figures/setup-diagram.pptx`, and the PDF in
the paper was exported from it by hand. Instead of exporting and uploading
it again every time you change it, have the pipeline do it.

On Overleaf, hover over the diagram's `\includegraphics` line. Under
**Define origin**, Calkit suggests it's exported from
`figures/setup-diagram.pptx`, since it has the same name, so click
**Confirm**, then **Add export step**. Calkit on your
laptop adds a step to the pipeline that exports the slide to PDF, with
PowerPoint, or with LibreOffice if you don't have PowerPoint.
Click **Run locally and sync** in the Calkit sidebar to run it and sync it
to the paper.

<!-- TODO: once the browser extension is released with Add export step
running and syncing by itself, drop the Run locally and sync click -->

<!-- Screenshot: img/overleaf-paper/define-origin-exported.png
Defining the diagram's origin as exported from setup-diagram.pptx. -->

You keep drawing in PowerPoint. From now on, whenever the pipeline runs and
the PowerPoint file has changed, the diagram in the paper is exported
again, and the PowerPoint file is saved with the rest of the project, so
it's backed up and every version of it is kept.

## Change a figure and watch the paper react

<!-- TODO: needs human review -->

Every component now knows what makes it, so the paper can tell when one
has fallen behind.
In the Calkit sidebar on Overleaf, click **Open in VS Code**, which opens
the project on your laptop.
Open `plot_spectra.py` and change how the plot looks, e.g., add a grid on
the line after `ax.legend()`:

```python
ax.grid(alpha=0.3)
```

Save the file, but don't run it.
Back on Overleaf, the spectra plot is marked out of date: the script that
makes it has changed since it last ran, so the figure in the paper is no
longer what the analysis makes.
Click **Run locally and sync** in the Calkit sidebar.
Calkit on your laptop runs the one stage that's out of date, saves the
project, and syncs the paper, and the new plot is in the PDF the next time
Overleaf compiles it.

The diagram works the same way: change the slide in
`figures/setup-diagram.pptx` in PowerPoint, save it, and the diagram is out
of date on Overleaf until you run and sync.

## Take another measurement and run everything once

<!-- TODO: needs human review -->

A paper started early keeps changing as the work does.
Let's say the fit looked thin at the warm end, so you ran one more sample,
at 55 °C.
The spectrophotometer exported it to its folder, next to `dye-fading`, as
`spectrophotometer/2026-03-19_run05_55C.csv`.
Copy that file into `dye-fading/data`, in VS Code or your file manager.

Back on Overleaf, more than one thing is out of date this time: the spectra
plot, the decay plot, and the rate constant, since what makes each of them
reads `data`.
You don't need to remember that, or which notebook to run first.
Click **Run locally and sync** once.
Calkit runs the script and the fit, then the Arrhenius notebook, since it
reads the rates the fit saves, and leaves alone what the new run doesn't
reach, i.e., the diagram.
In the PDF, both plots have a fifth run, the Arrhenius plot has a fifth
point, and the activation energy has changed, in the abstract and the
results at once.

Whatever changes, i.e., data, code, or a slide, the paper shows what's
behind, and one click brings all of it up to date.

Two things didn't follow, since nothing connects them to the analysis.
The abstract and the introduction still say four temperatures, and the
table of rate constants still has four rows, typed by hand.
We'll fix both next.

## Add something new

<!-- TODO: needs human review -->

So far we've connected what the paper already had.
Now let's add to it, working on your laptop, where the paper is in the
project's `paper` folder, next to the analysis: the table of rate constants,
made from the analysis this time, and a new figure, of the dye's half-life
at each temperature.

### With a coding agent

Open a terminal in VS Code, or with **New terminal** in the Calkit sidebar
on Overleaf, and launch a coding agent, e.g., `claude`.
Ask it for both, and to sync when it's done:

> Replace the typed table of rate constants in the paper with one made from
> `results/rates.csv`, and say five temperatures where it says four.
> Add a figure of the dye's half-life against temperature to the results,
> from a new script.
> Then run the pipeline and sync with Overleaf.

### By hand

In VS Code, open `paper/main.tex` and change four temperatures to five in
the abstract and the introduction.
Then replace the typed table, from `\begin{tabular}` to `\end{tabular}`,
with one read from the file the fit saves:

```latex
\cktable[
    headers={Temperature ($^\circ$C), $k$ (min$^{-1}$)},
    formats={d, .4f}
]{results/rates.csv}
```

For the figure, make a new file, `plot_half_life.py`, next to the other
script:

```python
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

rates = pd.read_csv("results/rates.csv")
fig, ax = plt.subplots(figsize=(4, 3))
ax.semilogy(rates.temp_C, np.log(2) / rates.k_per_min, "o-")
ax.set_xlabel("Temperature (°C)")
ax.set_ylabel("Half-life (min)")
fig.tight_layout()
fig.savefig("figures/half-life.png", dpi=200)
```

Run it from a terminal in VS Code with `calkit xr`, which also adds it to
the pipeline, with what it reads and what it saves:

```sh
calkit xr plot_half_life.py
```

Add the figure to the results in `paper/main.tex`:

```latex
\begin{figure}[h]
    \centering
    \ckfigure[width=0.5\textwidth]{figures/half-life.png}
    \caption{Half-life of the dye at each temperature.}
    \label{fig:half-life}
\end{figure}
```

Then, in VS Code's Calkit sidebar, click
**Run, Save, and Sync with Overleaf**.

### Back on Overleaf

The table has a row for every run, and the new figure is in the results.
Neither is flagged as having no defined origin: they arrived already
connected to what makes them, so there's nothing more to do on Overleaf.
The next run you take will be in the table too.

<!-- TODO: not in the workshop flow as of 2027-01-01, which adds something
new on the laptop rather than on Overleaf; text kept. An add value button
in the Calkit badge menu, as first written here, isn't built.

## Add a value without leaving Overleaf

Let's say we want to expand the analysis a little and
calculate one more number to cite in the paper.
Let's open up the existing analysis script directly in Overleaf,
by hovering over the spectra plot and clicking **Edit here**,
compute another variable, save it in the result JSON file,
and add it to the paper by right-clicking in the editor and clicking
**Insert from Calkit…**.
Open `results/spectra.json` and
you'll see the new key we added to the result is already there to
select, and when we click it the `\ckvalue` command is inserted
in the Overleaf editor.
-->

<!-- TODO: not in the workshop flow as of 2027-01-01; text kept.

Let's also try editing the paper itself.
Change some of the text and open the PDF preview in VS Code.
Make a comment by highlighting some text in the PDF.
Click the run+sync button again and head back to Overleaf.
If we show comments on the PDF, the ones we made locally are visible in
both places.
-->

## Check the references

<!-- TODO: needs human review -->

The introduction cites two references nobody has checked.
Open a terminal in the project, in either VS Code or Overleaf, and run:

```sh
calkit check references paper/main.tex
```

Calkit finds each cited key in `references.bib` and looks each entry up in
Crossref, DataCite, OpenAlex, and arXiv.
It reports two problems.
One key is in no bibliography, which is why the PDF shows `[?]` in its place.
The other has an entry, but its DOI isn't registered anywhere, which is what
a made-up reference looks like, e.g., one an AI model wrote.
Neither supports its sentence, so delete both citations, and the made-up
entry from `references.bib`.

<!-- TODO: put this section back once it's built: a new release button in
the sidebar, connecting CaltechDATA and Figshare accounts through calkit.io,
inserting the compendium statement from the badge, `\ckrelease`, and deleting
a draft release from the sidebar. Today, `calkit new release --to caltechdata`
and `calkit rm release` work from a terminal, with a token made by hand.

## Create a project release to submit with the paper

In the releases section of the sidebar, click the new release
button.
You can choose to release to Figshare, Zenodo or CaltechDATA
(for Caltech users only).
On creation, you'll be prompted to connect your account to calkit.io
if necessary,
and a draft record in the archival system will be created.
You'll also notice a new entry has been added to `references.bib`.
From the Calkit badge on Overleaf,
insert a Calkit compendium statement to point readers to the article.
Replace the sentence in the "Data availability" section with it and
you'll see the `\ckrelease` command, which will show in the PDF as:

> All the code and data to reproduce these results is available from [x].

`[x]` will cite the archive by DOI in references.bib.
Note that if this were a real publication you'd want to publish the draft
before submission.
For each paper revision, you'll want to create a new release as well.
On acceptance, you can create v1.0.
Since this is an exercise, delete the draft release from the sidebar,
which will delete from both the Calkit project and the archival service.
-->

## Wrapping up

In this tutorial you learned how to keep your analysis connected to your
writing for single-button reproducibility without losing the collaboration
convenience of Overleaf.
You can now iterate on any part of your project without
having to worry about if updates made their way into the final copy.
You can also feel confident that your project will run successfully
for someone else, thereby enabling them to build upon your work more quickly
and easily.

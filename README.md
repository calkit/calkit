<p align="center">
  <a href="https://calkit.org" target="_blank">
    <img width="40%" src="docs/img/calkit-no-bg.png" alt="Calkit">
  </a>
</p>
<p align="center">
  <a href="https://docs.calkit.org" target="_blank">
    Documentation
  </a>
  |
  <a href="https://docs.calkit.org/tutorials" target="_blank">
    Tutorials
  </a>
  |
  <a href="https://github.com/orgs/calkit/discussions" target="_blank">
    Discussions
  </a>
</p>

<!-- INCLUDE: docs/index.md -->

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
[installation documentation](https://docs.calkit.org/installation).

<!-- END INCLUDE -->

## Installation

<!-- INCLUDE: docs/installation.md +1 -->

On Linux, macOS, or Windows Git Bash,
install Calkit and [uv](https://docs.astral.sh/uv/)
(if not already installed) with:

```sh
curl -LsSf install.calkit.org | sh
```

Or with Windows Command Prompt or PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm install-ps1.calkit.org | iex"
```

Both install shell completion for `calkit` and `ck`.
To also [link this machine to the hub](https://docs.calkit.org/compute),
which connects its workspaces to it,
pass `--link`:

```sh
curl -LsSf install.calkit.org | sh -s -- --link
```

```powershell
powershell -ExecutionPolicy ByPass -c "& ([scriptblock]::Create((irm install-ps1.calkit.org))) --link"
```

Pass `--no-shell-completion` to skip installing shell completion.
The scripts also let the [browser extension](https://docs.calkit.org/browser-ext) work
with projects on this machine; pass `--no-browser` to skip that.

If you already have uv installed, install Calkit with:

```sh
uv tool install calkit-python
```

You can also install with your system Python:

```sh
pip install calkit-python
```

To effectively use Calkit, you'll want to ensure [Git](https://git-scm.com)
is installed and properly configured.

<!-- TODO: needs human review -->

On macOS, the install script starts installing Git with Apple's
Command Line Tools if it's missing, in a dialog where you click **Install**.
With projects on the hub, Git pushes to and pulls from GitHub with your
Calkit account, so you don't need to sign in to GitHub on this machine,
unless you've set up Git's GitHub credentials yourself, which it keeps
using.

You may also want to install [Docker](https://docker.com),
for environments that run in containers;
LaTeX doesn't need it, since Calkit installs TeX Live itself.
If you want to use a [Calkit hub](https://docs.calkit.org/hub)
for collaboration and backup as a DVC remote,
you can [connect to the hub](https://docs.calkit.org/hub) with:

```sh
calkit hub login
```

If you use AI agents like Claude, Copilot, or Codex,
see [AI tools](https://docs.calkit.org/ai-tools)
to learn how to install agent skills for working with Calkit.

### Upgrading

Calkit checks for a new version once a day.
If it was installed with uv, as above, or pipx,
it upgrades itself in the background,
so your next command runs on the new version
and starts by telling you which version that is.
Otherwise, it tells you a new version is available.
While [Windows Smart App Control](#windows-smart-app-control) is on,
it only tells you,
since Smart App Control could block files an upgrade brings in.

To be told about new versions but not upgrade automatically, run:

```sh
calkit config set auto_upgrade false
```

To stop checking for new versions altogether, run:

```sh
calkit config set auto_upgrade no-check
```

To upgrade by hand at any time, run:

```sh
calkit upgrade
```

### Use without installing

If you want to use Calkit without installing it,
you can use uv's `uvx` command to run it directly:

```sh
uvx ck9 --help
```

### Nix

Calkit ships a [flake](https://nixos.wiki/wiki/Flakes) at the root of
its repo, so [Nix](https://nixos.org/) users can pull the CLI into their
environments alongside their other tools.

Run it ad hoc without installing:

```sh
nix run github:calkit/calkit -- --help
```

Drop into a shell that has `calkit`, `git`, and `uv` on `PATH`:

```sh
nix shell github:calkit/calkit
```

Add it to your own `flake.nix` as an input:

```nix
{
  inputs.calkit.url = "github:calkit/calkit";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs, calkit }: {
    devShells.x86_64-linux.default =
      nixpkgs.legacyPackages.x86_64-linux.mkShell {
        packages = [ calkit.packages.x86_64-linux.default ];
      };
  };
}
```

Then `nix develop` will give you a shell with the Calkit CLI ready to
use. To pin a specific Calkit release inside the shell, set the
`CALKIT_VERSION` environment variable (e.g. `CALKIT_VERSION=0.41.0`)
before invoking `calkit`.

The flake is currently a thin wrapper around `uvx --from calkit-python
calkit`. It depends on `uv` from `nixpkgs` and fetches the published
wheel from PyPI on first use. This trades a fully Nix-native build for
zero version-drift maintenance, and avoids the macOS `docx2pdf` /
`appscript` and JupyterLab labextension build issues that block a pure
nixpkgs derivation today. If you want a fully nixpkgs-native build,
see the community [`calkit-nix`](https://github.com/dwinkler1/calkit-nix)
flake.

Nix isn't supported natively on Windows; run Calkit inside
[WSL2](https://learn.microsoft.com/en-us/windows/wsl/install) and use
the flake there.

### Running against a specific version

If a project requires a Calkit version other than the one you have
installed, use the top-level `--use-version` flag to re-invoke the CLI
under that release without changing your installation:

```sh
calkit --use-version 0.38 run
```

This re-execs the CLI via `uvx --from calkit-python@<version> calkit`,
so it requires [uv](https://docs.astral.sh/uv/) on `PATH`.
You can also declare a minimum version in `calkit.yaml`;
see
[Pinning the Calkit CLI version](https://docs.calkit.org/requirements#pinning-the-calkit-cli-version).

### Calkit Assistant

For Windows users, the
[Calkit Assistant](https://github.com/calkit/calkit/tree/main/assistant)
app is the easiest way to get everything set up and ready to work in
VS Code, which can then be used as the primary app for working on
all scientific or analytical computing projects.
Download the executable from the latest
[assistant release](https://github.com/calkit/calkit/releases?q=assistant%2Fv&expanded=true).

![Calkit Assistant](https://github.com/calkit/calkit/blob/main/assistant/resources/screenshot.png?raw=true)

### Windows Smart App Control

Smart App Control is a Windows 11 security feature
that blocks programs and libraries it can't verify,
either by a trusted signature
or by Microsoft's cloud-based reputation service.
Many of the files Calkit and Python environments rely on aren't signed,
e.g., the `calkit.exe` launcher uv creates,
the Python interpreters uv downloads,
and compiled modules in packages like pandas or h5py,
so Smart App Control may block them.
Since its decisions come from a cloud service,
a file that ran yesterday can be blocked today.

Signs that Smart App Control blocked something include:

- A "Part of this app has been blocked" notification from Windows Security,
  e.g., when VS Code starts Calkit.
- uv reporting that querying Python failed with exit status `0xc0e90002`.
- Python failing to import a compiled module with
  `An Application Control policy has blocked this file`.

Calkit links here when it sees one of these,
or when an environment fails to build while Smart App Control is on.
To see whether it's on, open Windows Security
and go to **App & browser control** > **Smart App Control settings**.
It only blocks files when set to **On**, not in **Evaluation** mode.

To get Calkit running again,
uninstall and reinstall it,
since `uv tool install --reinstall` can fail on the blocked Python
before it gets to reinstalling it:

```sh
uv tool uninstall calkit-python
uv tool install calkit-python
```

To rebuild a project environment with a blocked file, run:

```sh
calkit check env -n {environment name} --force
```

If blocks keep coming back,
turn Smart App Control off in the same settings page.
Depending on your version of Windows,
you may not be able to turn it back on without resetting Windows.
On a computer your organization manages,
an App Control policy set by your IT department can cause the same errors,
so ask them to allow the files instead.

<!-- END INCLUDE -->

## Quickstart

<!-- INCLUDE: docs/quickstart.md +1 -->

<!-- prettier-ignore -->
> [!NOTE]
> `ck` is an abbreviated alias for the `calkit` executable.
> All `calkit` commands can be run as `ck` instead, e.g., `ck save -am "..."`.

Research projects exist to answer questions.
They involve collecting data,
analyzing it,
creating figures and calculating numbers,
and finally writing about the answers and why they make sense.
Here we'll see what's involved in setting that up.

### Create a project

First, create a project from a template:

```sh
calkit new project phd \
    --title "PhD research" \
    --template calkit/example-basic
```

The title can be changed later, but the name is more difficult to change,
so it's a good idea to keep the name general.
A single project can hold multiple investigations,
e.g., a grad student might use one project for their entire PhD,
with a question and a paper for each study.

Add the `--hub` flag to create the project on
[a Calkit hub](https://docs.calkit.org/hub) for backup and sharing.
This requires an account,
but can be set up later,
so we'll leave it off for now.

### Look at the question

Open up `calkit.yaml`.
Near the top you'll see the project's research question:

```yaml
questions:
  - question: How does the system respond to increasing $x$?
    hypothesis: The value of $y$ increases linearly with $x$.
    answer: $y$ increases quadratically with $x$, not linearly
      ($R^2 = {r2:.3f}$ for the quadratic fit).
    evidence:
      - kind: figure
        path: figures/x-vs-y.png
      - kind: value
        path: results/summary.json
        key: r_squared_quadratic
        name: r2
```

The answer lists the evidence that supports it,
and `{r2}` is read from one of those files rather than typed in by hand.
We can see the rendered answer with:

```sh
calkit show question 1
```

```markdown
## 1. How does the system respond to increasing $x$?

`H A - -`

**Hypothesis:** The value of $y$ increases linearly with $x$.

**Stages:** `collect-data`, `analyze`

**Answer:** $y$ increases quadratically with $x$, not linearly ($R^2 = 0.985$ for the quadratic fit).

### Evidence

- Figure `figures/x-vs-y.png`
- Value `results/summary.json` as `r2` at `r_squared_quadratic` = 0.985
```

The evidence files are produced by the pipeline,
so if the data changes,
the figure and number become stale,
and so does the answer that depends on them.

We recommend writing questions down first in your own projects as well.
It makes clear what evidence you need to produce,
and everything else in the project exists to produce it.

### Run the pipeline

```sh
cd phd
calkit run
```

```
Running stage 'collect-data':
Running stage 'analyze':
Running stage 'build-paper':
Pipeline completed successfully ✅
```

<!-- TODO: needs human review -->

The pipeline has three stages:
collect the data,
analyze it to produce a figure, a table, and a results file,
and compile the paper,
which includes the figure, table, and numbers by their paths in the project.
You should now have a `paper/main.pdf` file.

<!-- TODO: needs human review -->

Calkit created the Python environment and installed TeX Live
automatically,
so there's no LaTeX to install yourself.
If something the project needs isn't installed, e.g., uv,
it will show you the command to install it and offer to run it:

```
App 'uv' is not installed.
  curl -LsSf https://astral.sh/uv/install.sh | sh
Run this to install 'uv'? [Y/n]
```

You can also run this check on its own with `calkit check reqs`.

### Make a change

Next, make an edit to `scripts/analyze.py` and check the project status:

```sh
calkit status
```

```
--------------------------- Questions ----------------------------
1 question, 1 with stale evidence
Run 'calkit check questions' for details.

---------------------------- Pipeline ----------------------------
Stale stages:
        analyze:
          stale outputs:
            figures/x-vs-y.png
            results/summary.json
            tables/fits.tex
          modified inputs:
            scripts/analyze.py
```

The figure, table, and results file are stale because the script that
produces them changed,
and the answer is stale because its evidence is.
We can see more detail with:

```sh
calkit check questions
```

```
1. [stale] How does the system respond to increasing $x$?
     figure figures/x-vs-y.png [stale] -- stage 'analyze' is out of date; run the pipeline
     value results/summary.json:r_squared_quadratic [stale] -- stage 'analyze' is out of date; run the pipeline

Questions answered: 1/1
Answers backed by current evidence: 0/1 ❌
```

So, editing the script made the project's answer stale,
and we were able to verify this from the CLI.
To bring everything back up to date, run the pipeline again:

```sh
calkit run
```

Only the stages affected by the change will rerun.
The paper is rebuilt with the new figure and numbers,
and the answer is backed by current evidence again.
This edit-and-run loop is the main way of working in a Calkit project,
and it keeps the paper in sync with the analysis.

### Save the project

```sh
calkit save -am "Tweak the fit"
```

This adds and commits all changes in one step,
putting code in Git and data and outputs in DVC,
so you don't need to decide which goes where.

At this point the project only exists on your machine,
so there's nowhere to push to.
Calkit will offer to set that up:

```
This project isn't connected to a hub, so there's nowhere to push its
code and data.
Connect it now? [Y/n]
```

Answering yes creates the project on a [hub](https://docs.calkit.org/hub),
which backs it up,
stores data and outputs that are too big for Git,
and makes it available to collaborators,
if you choose to add them.
After that, `calkit save` will push everything to the right place,
and a collaborator can clone the project and reproduce it with
`calkit run`.

Answering no is fine too.
The commit has already been made,
and the project can be connected later with `calkit update hub`.

<!-- TODO: needs human review -->

A project cloned from GitHub can push its code there,
but not its data.
When you save or push data in DVC,
`calkit save` and `calkit push` offer a hub's storage
instead of leaving the data on your machine,
and log you in to the hub first if you aren't.
Answer no and they won't ask again on that machine.

### Next steps

Add your own data and a script to process it with
[`calkit xr`](https://docs.calkit.org/pipeline),
which executes a command and records it as a pipeline stage.
To use Calkit with an existing project rather than a template, see
[the tutorial on existing projects](https://docs.calkit.org/tutorials/existing-project).

As the research goes on, add more questions.
Each entry in `questions` lists its own evidence,
so a new study can be a new question and the stages that answer it,
rather than a new project.

### With an AI coding agent

Simply tell the [AI agent](https://docs.calkit.org/ai-tools):

> Turn this folder into a Calkit project

or

> Create me a new Calkit project that answers the question: ...

<!-- END INCLUDE -->

## Get involved

We welcome all kinds of contributions!
See [CONTRIBUTING.md](CONTRIBUTING.md) to learn how to get involved.

## Acknowledgements

<!-- INCLUDE: docs/acknowledgements.md +1 -->

Calkit is supported by the
[Caltech Schmidt Academy of Software Engineering](https://sase.caltech.edu).

<p align="center">
  <a href="https://sase.caltech.edu" target="_blank">
    <img width="40%" src="docs/img/caltech.png" alt="Caltech SASE">
  </a>
<a href="https://schmidtsciences.org/" target="_blank">
    <img width="40%" src="docs/img/schmidt-sciences.png" alt="Schmidt Sciences">
  </a>
</p>

<!-- END INCLUDE -->

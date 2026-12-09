# Using AI tools with Calkit

AI coding agents like Claude Code, GitHub Copilot, Cursor, OpenAI Codex, Gemini
CLI, et al.,
can help you create and maintain Calkit projects.
This page explains how to give each tool additional context to be as
effective as possible.

There are two layers of context to provide:

1. **Project instructions**: What _this project_ is doing (you write this,
   per project)
2. **Calkit skills**: How Calkit works in general (Calkit installs this
   once, globally)

## The golden rule: Agents create code, the pipeline creates outputs

An AI agent working in a Calkit project should never produce derived artifacts
directly.
It must not save a figure, an executed notebook, a compiled PDF,
or any other computed result on its own.
All derived outputs must come from the
pipeline so their _provenance_ is unambiguous.
This is important because these artifacts are used as evidence to back up
results to research questions, so the process used to create that evidence
must be fully auditable and reproducible.
An agent saving a figure directly without saving the code to do so
is similar to a human doing it, i.e.,
the process is then documented as hearsay.

The correct pattern:

1. Agent writes or modifies source code, scripts, notebooks, or `calkit.yaml`
2. Human (or a CI check) runs `calkit run`
3. The pipeline produces the derived outputs with full provenance

If an agent saves a figure by running a script and committing the result,
provenance is broken: there is no record of the environment, the exact inputs,
or the process that produced the file.
The `dvc.lock` file will not reflect it
and `calkit status` will not know it is stale.

The same applies to Jupyter notebooks: An agent should not execute a notebook
and commit the result. It should ensure the notebook is defined as a
`jupyter-notebook` pipeline stage so `calkit run` executes it in the correct
environment with tracked provenance.

## Step 1: Write project-level instructions

Create an `AGENTS.md` at your repo root that explains the project to any
agent. Keep it short and focused on what is unique to your project:

```markdown
# Agent instructions

This project studies fluid dynamics in turbine blades using CFD simulations.

The pipeline:

- Runs simulations with OpenFOAM in a Docker environment (`scripts/`)
- Post-processes results with Python notebooks in `notebooks/`
- Compiles a LaTeX paper in `paper/`

All derived outputs must be created as pipeline stages in `calkit.yaml`.
Do not run scripts manually outside of `calkit run`.
```

For Claude Code, create a `CLAUDE.md` at the repo root with the same content
(or have it point to `AGENTS.md`).

## Step 2: Install Calkit skills globally

Calkit ships agent skills covering `calkit.yaml` structure, stage
kinds, environment types, and CLI commands.

<!-- TODO: needs human review -->

To install Claude Code, Codex, or OpenCode along with Calkit's plugin, run
one of:

```bash
calkit install claude
calkit install codex
calkit install opencode
```

If the agent is already installed, this only adds the plugin.
To update the plugin in every agent on this machine, run:

```bash
calkit update agent-skills
```

### Claude Code

Claude Code supports a plugin system that loads skills on demand.
Install the Calkit plugin with:

```
/plugin marketplace add calkit/calkit
/plugin install calkit@calkit
```

This gives you these action skills:

- **`/calkit:create-pipeline`**: converts an ad hoc repo into a reproducible
  pipeline end-to-end
- **`/calkit:add-pipeline-stage`**: adds a single stage to an existing pipeline
- **`/calkit:build-paper-pipeline`**: builds the pipeline stages your
  manuscript's TODO comments ask for, working backwards from the writing,
  and keeps the project's questions and answers matching the paper. See
  [writing first](tutorials/writing-first.md).
- **`/calkit:connect-overleaf-project`**: connects an Overleaf project, e.g., a
  paper, thesis, or poster, to a Calkit project and its associated
  code and data, so its figures, tables, and numerical values
  update automatically
- **`/calkit:check-questions`**: reviews whether the project's answers still
  follow from their evidence
- **`/calkit:review-paper`**: helps peer review a manuscript, checking its
  references, trying to reproduce its results, and filing your comments,
  while leaving the judgment to you. See
  [peer reviewing a paper](tutorials/peer-review.md).
  <!-- TODO: needs human review -->
- **`/calkit:resolve-merge-conflicts`**: resolves merge conflicts, choosing
  for each pipeline stage which run's results to keep. See
  [merging branches](version-control.md#merging-branches).
- **`/calkit:start-from-kit`**: starts a new project from a figure, PDF,
  or page with an embedded [kit](kits.md), so you can build on how it was
  made, crediting the project it came from.
  <!-- TODO: needs human review -->

Calkit conventions are loaded automatically whenever you work in a Calkit
project.

<!-- TODO: needs human review -->

The plugin also connects Claude Code to [calkit.io](https://calkit.io)
through its MCP server, so Claude can list, read, and create projects there,
and commit files to them.
The first time Claude uses it, you'll be asked to sign in to calkit.io in your
browser and approve access.

To enable auto-update, open `/plugin`, go to the Marketplaces tab, select
the calkit marketplace, and toggle auto-update on. Or update manually:

```
/plugin marketplace update
```

<!-- TODO: needs human review -->

### Codex

Calkit is also a Codex plugin marketplace with the same skills.
From a terminal, run:

```bash
codex plugin marketplace add calkit/calkit \
  --sparse .agents/plugins --sparse agent-plugin
codex plugin add calkit@calkit
```

The `--sparse` options keep Codex from cloning the whole Calkit repo.
You can also run `/plugins` in Codex and install it from the Calkit tab.
Start a new session afterward.
Type `$` to select a skill like `calkit:create-pipeline` explicitly.

Codex checks for updates when it starts and installs them automatically.
To update by hand, run:

```bash
codex plugin marketplace upgrade calkit
```

<!-- TODO: needs human review -->

### OpenCode

With OpenCode 2 or newer, run:

```bash
opencode plugin add 'git+https://github.com/calkit/calkit.git#main::path:agent-plugin'
```

This adds the skills with a `calkit-` prefix, e.g., `calkit-create-pipeline`.
OpenCode checks for plugin updates when it starts, but doesn't install them
on its own.
To update, run:

```bash
opencode plugin update
```

### Other AI agents

For other agents that read skills from `~/.agents/skills`, run:

```bash
calkit update agent-skills --copy
```

This copies skills into `~/.agents/skills`.
Run the same command again after
upgrading Calkit to pick up any updates.

For command details, see the
[CLI reference for `calkit update agent-skills`](cli-reference.md#subcommand-update-agent-skills).

## Connecting to calkit.io with MCP

<!-- TODO: needs human review -->

calkit.io has an [MCP](https://modelcontextprotocol.io) server at
`https://api.calkit.io/mcp`, so an agent can work with your projects there
without a local checkout.
Its tools list, read, and create projects, and commit text files to them.
Signing in uses OAuth: the first time, you'll approve access in your browser,
and what the agent gets only works with these tools,
not the rest of your account.

The Claude Code plugin above sets it up.
To add it on its own in Claude Code:

```bash
claude mcp add --transport http calkit https://api.calkit.io/mcp
```

In Claude on the web or desktop, add it as a custom connector with that URL.

The Codex plugin sets it up for Codex too.
To add it on its own, or to sign in again:

```bash
codex mcp add calkit --url https://api.calkit.io/mcp
codex mcp login calkit
```

For OpenCode, add it globally, then run `/mcps` in OpenCode,
select `calkit`, and sign in:

```bash
opencode mcp add calkit --global --url https://api.calkit.io/mcp
```

Other clients that support remote MCP servers with OAuth sign-in,
where the client registers itself, can use the same URL.
Google Antigravity isn't known to work yet.

### Editing an Overleaf project

<!-- TODO: needs human review -->

If a project's paper is linked to Overleaf, an agent can edit it through the
MCP server too, as long as your Overleaf account is connected on calkit.io.
It syncs the linked folder with Overleaf, edits the files in the Calkit
project, then syncs again, so the changes show up on Overleaf
and anything changed there in the meantime is kept.

## What the Calkit conventions cover

The skills loaded by the plugins (or installed by
`calkit update agent-skills --copy`) include:

- The `calkit.yaml` schema: All top-level sections and their purpose
- All pipeline stage kinds and their required/optional fields
- Environment types (Python, R, Julia, Docker, MATLAB, etc.) and how to
  declare them
- Output storage (Git vs. DVC) and when to use each
- How Calkit relates to DVC: Why you usually don't need to edit
  `dvc.yaml` directly
- The `calkit xr` command for auto-detecting stage type, environment, and I/O
- Key CLI commands for running, checking, and committing
- The questions and answers workflow: Record a question, produce evidence
  with the pipeline, and write an answer that references it

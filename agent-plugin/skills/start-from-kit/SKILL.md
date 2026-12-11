---
name: start-from-kit
description: Start a new Calkit project from a figure, PDF, SVG, or HTML page
  with an embedded calkit (kit), to build on its pipeline, code, and data. Use
  when the user invokes `/calkit:start-from-kit`, shares a `.calkit.*` file,
  or asks to expand on, extend, or remix a figure or result made with Calkit.
---

<!-- TODO: needs human review -->

# Start a project from a kit

A kit is a zip of the project that made an artifact, embedded in the artifact
itself: the pipeline, the code, and the data small enough to carry.
Starting from one gives the user a project of their own to build on.

## Step 1: Check the file has a kit

```sh
calkit describe kit FILE
```

This says what the artifact is, which project and commit it came from,
and what the kit holds. It fails if the file has no kit, so say so and stop.

## Step 2: Create the project

Locally, with the CLI:

```sh
calkit new project PATH --from FILE
```

Add `--hub` to also create it on calkit.io, with a GitHub repo, and push.
The title defaults to the source project's.

Without the CLI, the user can upload the file on calkit.io instead:
when creating a project, "A figure, PDF, or page with a calkit".

Either way, unless the kit came from one of the user's own projects,
calkit.yaml gets a `derived_from` entry naming the source project,
its Git repo, the commit, the artifact, and the kit's SHA-256.
Don't remove it: it's how the new project credits where it started.
The source project's Git and DVC remotes are kept as `upstream`.

## Step 3: Reproduce before changing anything

```sh
calkit dvc pull -r upstream
calkit run
```

Pulling from `upstream` fetches data left out of the kit, if the user can
read the source project's storage.
If they can't, say which inputs are missing and ask before replacing them.
Look at what each stage runs before running it: a kit's pipeline is code
from someone else.

## Step 4: Build on it

Extend the pipeline rather than editing outputs, following the Calkit
conventions skill: new data as new inputs, new analysis as new stages,
new figures as new outputs.

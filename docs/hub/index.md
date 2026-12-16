# Calkit hubs

A Calkit hub is where Calkit projects are shared, backed up,
and collaborated on.
It serves as a project management interface and a DVC remote for easily
storing all versions of your data/code/figures/publications, interacting
with your collaborators, reusing others' research artifacts, etc.
The main hub is [calkit.io](https://calkit.io).

A hub is optional: projects are fully functional offline, and the Git repo
remains the source of truth.

To authenticate the CLI, execute:

```sh
calkit hub login
```

Note this will need to be done once per machine, e.g., once on your
personal laptop and once on an HPC cluster.

By default the CLI talks to calkit.io.
To target a different hub by default, e.g., one run by your lab, set:

```sh
calkit config set default_hub https://your-hub.example.edu
```

Commands that take a `--hub` option, like `calkit new project`, can also
target an instance one-off, e.g., `--hub staging.calkit.io`.

Which hub a command talks to is resolved the same way for every command:
the `CALKIT_HUB` environment variable, then the `hub` key in the
project's `calkit.yaml`, then `default_hub`, then calkit.io.
A hub is always named by its URL.
A project's `.env` file is loaded first, so `CALKIT_HUB` set there applies
to the whole project.

Like the rest of Calkit, the hub is free and open source, so
[you can run your own](self-hosting.md).

For how to bring other people into a project--collaborators, review
requests, and the work queue that comes back--see
[collaboration](../collaboration.md).

<!-- TODO: needs human review -->

## Adding projects to the hub

The project's `calkit.yaml` says which hub it's on,
with its `hub` key,
and the hub follows what the repo says:
a project is added, and its title and description updated,
when it's pushed,
not by editing it on the hub.
Editing a project's title or description on the hub commits the change to
its `calkit.yaml` instead.

A project is added to the hub when:

- `calkit push`, or `calkit save`, runs in a project whose `calkit.yaml`
  names a hub it isn't on yet.
  If it was on that hub before and has been deleted there,
  you're asked before it's added again.
  If the hub already has a project with that name for something else,
  the push stops,
  and the project needs a different `name`.
- A repo with a project on the hub is pushed,
  and a folder in it holds a project that names the same hub,
  e.g., one of several projects that
  [share a repo](../subprojects.md#projects-that-share-a-repo).

[Subprojects](../subprojects.md#on-the-hub) aren't added as projects of
their own:
each gets a page under its superproject's when the superproject is pushed.

Pushing never creates a Git repo without asking.
A project that doesn't name a hub is never added to one,
and pushing it only pushes to its Git and DVC remotes.

<!-- TODO: needs human review -->

## Searching

Searching the hub finds projects, and the figures, datasets,
publications, and subprojects that projects declare in their
`calkit.yaml` files.
Files Calkit only detects, e.g., an image in a `figures` folder,
show on the project's own pages,
but aren't searchable across projects.
To make one searchable, declare it,
e.g., a dataset under `datasets`,
and push.
See [declaring artifacts](../calkit-yaml.md#declaring-artifacts).

## Using DVC remotes other than a Calkit hub

It's possible to configure DVC to use a different remote storage location,
e.g., an AWS S3 bucket.
However,
any artifacts stored externally will not be viewable on the hub,
and permissions for these locations will need to be configured
for each collaborator manually.

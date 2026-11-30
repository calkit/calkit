# Subprojects

To place smaller projects in broader contexts, it can be helpful to define
_subprojects_ in folders of other, larger projects.
Subproject environments and pipelines are checked/run by default when
running parent or superproject pipelines.
Subprojects can be declared in `calkit.yaml` like:

```yaml
subprojects:
  - path: path/to/your/subproject
```

<!-- prettier-ignore -->
!!! tip
    Don't break projects into subprojects so small that they can't be
    understood or provide value outside of the superproject context.
    That can result in fragmentation, tight coupling, and slow development.

<!-- TODO: needs human review -->

## Creating a subproject

From the folder of the project it belongs to, run:

```sh
calkit new subproject studies/pilot
```

This creates `studies/pilot/calkit.yaml`,
lists the folder under `subprojects` in this project's `calkit.yaml`,
and commits both.
Its name and title come from the folder's name unless you give them with
`--name` and `--title`.
A subproject's name only has to be unique within its superproject.

A folder that already holds a project, i.e., has its own `calkit.yaml`,
can be made a subproject the same way.
Its `calkit.yaml` is kept as it is.

A subproject shares its superproject's Git repo and DVC storage,
so it's saved, pushed, and pulled with it.

<!-- TODO: needs human review -->

## Projects that share a repo

A project can also sit in a folder of a repo without being a subproject,
e.g., Calkit's own examples, which live in the `examples` folder of the
Calkit repo.
These are separate projects stored together:
the project at the top of the repo doesn't run their pipelines or list
them under `subprojects`,
and each one has its own name, which has to be unique for its owner,
like any project's.

The difference is what the projects are for.
Subprojects are parts of a larger study that add up to its goal,
e.g., an experiment and the analysis of it.
Projects that share a repo are only stored together,
e.g., examples, or a lab's related studies kept in one repo.

<!-- TODO: needs human review -->

## On the hub

A subproject gets a page under its superproject's on the hub,
e.g., `calkit.io/owner/study/subprojects/pilot`,
with its own pipeline, figures, files, and so on,
once the superproject is pushed.
It's listed on the superproject's home page and found by searching the hub,
but not listed with its owner's other projects.
If a subproject is already its own project on the hub,
e.g., a Git submodule whose repo was added to the hub separately,
it keeps its page and is shown as part of the superproject.

A project that shares a repo without being a subproject gets its own page
on the hub,
which says which repo it's in.
It's added when the repo is pushed,
as long as its `calkit.yaml` names the hub, e.g.,
`hub: https://calkit.io`.
A project that doesn't name a hub stays off it,
so, e.g., a test fixture or a copied example isn't added by accident.

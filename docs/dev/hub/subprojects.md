# Subprojects in the database

<!-- prettier-ignore -->
!!! note
    This document was written by Anthropic's Claude Code.

<!-- TODO: needs human review -->

Why the Calkit Hub stores subprojects the way it does,
and what's left to build.
The model says what's stored:
`Project` in `hub/backend/app/models/core.py`,
with how a push changes it in `sync_repo_projects` in
`hub/backend/app/projects.py`.
Added in #2247.

## What a subproject is for

A subproject is a project its superproject's `calkit.yaml` lists under
`subprojects`,
so the superproject's pipeline can depend on its outputs and run it.
Its files come from a folder of the superproject's repo or from a Git
submodule,
and perhaps a subtree someday;
either way it's a subproject.
For example,
a thesis can list a repo per experiment, simulation, and paper as
submodules,
so they share data and figures.

A project in a folder that nothing lists is a neighbor:
it shares the repo and nothing else.

## Why a row in `project`

Everything the hub does for a project,
e.g., its pipeline, figures, storage, and comments,
hangs off `project.id`:
about 17 tables point at it,
and about 149 API routes look a project up by owner and name.

## Why `subproject_name`

These were considered:

- **The address in `name`, e.g., `calkit~decisions`.**
  What #2247 did first.
  The lookup by owner and name finds it without a join,
  but the chain is stored twice,
  in the string and in `superproject_id`,
  with only our code keeping them agreeing,
  and renaming a parent means renaming every descendant.
- **The subproject's own name in `name`,
  with `superproject_id` in the unique index.**
  Every lookup by owner and name then has to add
  `superproject_id IS NULL`,
  or `calkit/decisions` quietly finds a subproject.
- **The superproject's name in `name`, with `subproject_name` beside it.**
  The lookup by owner and name then matches the superproject and all its
  subprojects,
  and the unique index has to be partial.
- **An `is_subproject` flag in the unique index.**
  Two projects of one owner then can't both have a `figs`.
- **A `subproject` table holding the subproject itself.**
  Its rows have no `project.id`,
  so nothing above works for them.
- **A link table.**
  A folder has one superproject and goes with it,
  which a many-to-many table doesn't enforce.

## Addresses

The API's routes take a project in one path segment,
so a subproject goes by its chain's names joined with `~`.
A `/subprojects/{name}` prefix per level,
as in the web app's URLs,
can't be matched by one route pattern at any depth.
It's not `:`,
since the CLI already reads `someone/paper:figures/plot.png` as a file
in a project.

## Access

A subproject in a folder has its root's access and no grants of its own,
since anyone who can read the repo can read the folder.

## Submodules

A submodule's folder is empty in the hub's checkout of its superproject,
so a nested submodule's row has its own repo's URL and no path,
and is read from that repo,
at its latest commit rather than the one its superproject pins.
Anyone who can push to the superproject can name any repo there,
readable to them or not,
so GitHub decides who can do more than read a public one,
for each user,
and its title isn't searched while it's private.
Each superproject nesting a submodule has its own row for it.
When the repo is added to the hub,
the adding account's one nested row for it becomes the repo's project,
keeping its data,
other than its DVC objects, which are pushed again
and stay in the superproject's storage too,
if whoever adds it can administer the superproject,
whose discussion that data is.
Otherwise the nested rows stay,
and each superproject shows its own until it's deleted.

<!-- TODO: needs human review -->

Its DVC objects go in a folder of its own,
named for its top-level project and its repo,
e.g., `paper~someone~solver`,
so it's found again if the submodule is deleted and nested again,
in the storage its top-level project uses,
or the hub's if that's dedicated to the top-level project.
Reads fall back to the top-level project's folder,
which has what was pushed before there was one.

<!-- TODO: needs human review -->

## Moved folders

A project keeps its row when its folder is moved,
so its comments and links to it aren't lost.
Only one whose folder is gone is moved,
and how the hub knows where to depends on its kind:

- A project of its own is known by its name,
  which is in its URL and unique to its owner,
  so the folder that declares it is where it is now.
  If its name changes too, it's a new project.
- A subproject is known by being listed.
  It's the newly listed one its files were moved to,
  or else the one with its name,
  which couldn't be added while the old one has that.

Files are followed through each commit on the default branch that took the
project's folder away,
to the one folder that commit added with most of them.
Files the rest of the repo has too, e.g., from a template, don't count,
nor do those of projects nested in the folder.

A subproject is called what the CLI calls it,
so it takes the name its `calkit.yaml` gives it, or its new folder's.

A `ProjectFormerLocation` row has each address and folder a project had.
Its old address leads to it unless another project has that address now,
other than to delete it,
as long as it's still in the same superproject,
since that's whose access and storage the address is taken to be.
The row also has the commit that moved it,
so a commit or branch without that one is read, and written, in the old
folder,
unless it made the move itself, e.g., on a branch that was squashed.
What's in the folders can't say which one it was in,
since another project may have been in either.
If a force push takes that commit out of the history,
the one that added the new folder is used instead.

These rows are only in the database, so rebuilding it would lose old links.
`calkit mv` could record moves in `calkit.yaml` instead,
but folders can be moved without it.

A warm brings the projects in line with the repo before anything else,
since the rest of it reads their folders.

## Later

- Following a project moved between the root of its repo and a folder.
- Following projects moved to each other's folders in one push,
  e.g., `exp-2` to `exp-3` and `exp-1` to `exp-2`.
  A page whose folder isn't gone stays with it,
  though it has another project now.
- Show what a push skipped,
  e.g., a name already used,
  on the lead project's page until a push no longer hits it,
  and have `calkit push` warn when two `calkit.yaml` files in a repo
  declare the same `name` for the same `hub`.
  Today it's only logged.
- Private folders,
  e.g., for a journal review:
  a subproject row with grants of its own.
  Git shows every folder to anyone who can read the repo,
  so its files would have to be in private DVC storage or a private
  submodule.
- Reading a nested submodule at the commit its superproject pins.
- Subprojects of a nested submodule.
- DVC objects stored by project rather than under the top-level project's
  name,
  so a project with objects stored can be nested or made top-level,
  which for now is refused.
  A subproject's own objects are mixed in with its top-level project's,
  so they're only known by its DVC pushes,
  not, e.g., files uploaded through the web app.
- A nested submodule's visibility for listings that read `is_public`,
  e.g., datasets,
  is only rechecked on a push to its superproject.
- Warming an org's nested submodule as a member GitHub lets read it,
  rather than the org's top member.
- A nested submodule's DVC objects are looked for on the hub,
  in its own folder and then its top-level project's,
  though its own `.dvc/config` may name another remote.
- A normalized `repo_key` column,
  e.g., `github.com/o/r`,
  so `uq_project_repo_path` is a plain index
  and catches `www.`, `http`, and trailing slashes too.
- A `root_id` column,
  if walking up to the root gets slow.
- Following a subproject moved to another superproject,
  which for now is added again there.
- A `project_id` on `MachineWorkspace`,
  which refers to projects by owner and name,
  so a move or rename doesn't orphan a workspace.
- A foreign key on `(superproject_id, owner_account_id)`,
  so the database enforces that a subproject has its superproject's
  owner.
- Redirects from a neighbor's old URL once it becomes a subproject.

## Open questions

- Whether a subproject its superproject stops listing,
  and which can't become a neighbor,
  should be deleted rather than kept nested.
- `derived_from_project_id`,
  or `template_project_id` if it should only ever mean templates.

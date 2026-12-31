# Version control

Keeping a history of all changes to the project
is one of the pillars of reproducibility,
and using a real version control system (VCS) instead of, e.g., ad hoc
file name suffixes is a must to improve efficiency and avoid mistakes.
However, the current de facto VCS,
[Git](https://git-scm.com),
was designed primarily for complex software development projects,
and thus provides lots of control and flexibility,
but with a daunting learning curve.

Since most of the value of using version control for research
projects comes from
simply saving checkpoints of the project files so it's clear if they have
changed, or so they can be reverted if something is broken,
Calkit provides a simplified interface that focuses on just that.
Additionally,
since Git was not designed for large and/or binary files,
Calkit uses [DVC](https://dvc.org) to version these file types.

[GitHub](https://github.com) is currently the most popular location to back up
Git repositories, or repos, remotely, but like Git,
is primarily designed for software development.
Similar to how Calkit is a layer on top of Git,
The Calkit hub ([calkit.io](https://calkit.io))
integrates with GitHub to add a more purpose-built
interface for research projects.
It also serves as a default DVC remote,
so users are not required to provision their own.

Though Calkit adds a simplified interface on top of Git and DVC,
the lower-level tools `git` and `dvc` can be used if desired, e.g.,
for more complex operations.

## Typical workflow

In order to start working on a project,
the project repository must exist on your local machine.
This can be achieved either by creating a new repo or
downloading, or "cloning," an existing one from a remote.
After a repo exists on your local machine,
it is typical to repeat the cycle of
committing new or changed files with a message describing them,
and then pushing those commits to the remote.
This can be achieved with three workflow variants that trade off
automation for control.

The simplest and most hands-off uses `calkit save`,
which will automatically make decisions about which files belong in Git
which belong in DVC, which don't belong in either,
commit them,
and push them to the hub all with a single command:

```mermaid
graph LR
    init[calkit clone
         or
         calkit new project]
    --> edit[create or
             edit files]
    --> save[calkit save -am
             'Your message here']
    --> edit
```

The `-a` flag indicates that we want to save all relevant files
and the `-m` flag indicates that we are providing a message describing
the changes.
If omitted, Calkit will prompt the user for a message.

If more control is desired,
the `save` step can be broken down into `add`, `commit`
and `push` steps.

```mermaid
graph LR
    init[calkit clone
         or
         calkit new project]
    --> edit[create or
             edit files]
    --> add["calkit add
            {path1}
            {path2}
            ..."]
    --> commit[calkit commit -m
               'Your message here']
    --> push[calkit push]
    --> edit
```

The `add` step can be skipped for files that have been previously committed
by adding the `-a` flag:

```mermaid
graph LR
    init[calkit clone
         or
         calkit new project]
    --> edit[create or
             edit files]
    --> commit[calkit commit -am
               'Your message here']
    --> push[calkit push]
    --> edit
```

If you have a collaborator working on the same project,
any time they have pushed commits,
you will need to pull before being able to push yourself.

## Command reference

To view the help for any of these commands,
execute `calkit {command} --help`.

### `clone`

`calkit clone` will download and create a local copy of the project,
setup the default Calkit DVC remote and pull any files versioned with DVC.
The multi-step equivalent would be:

- `git clone`
- `calkit config remote`
- `dvc pull`

If the project is hosted on a hub, it can be referenced by
name rather than Git repo URL. For example:

```sh
calkit clone petebachant/strava-analysis
```

### `status`

`calkit status` will show the combined status from both Git and DVC.
For example:

```sh
$ calkit status
---------------------------- Project -----------------------------
Project status not set. Use "calkit new status" to update.

------------------------------ Git -------------------------------
On branch main
nothing to commit, working tree clean

------------------------------ DVC -------------------------------
No changes.

---------------------------- Pipeline ----------------------------
Pipeline is up to date.
```

### `save`

`calkit save` will create a commit and push to the remotes in one step.
It will automatically any ignore any files it deems to be inappropriate to
save in version control.
This provides the most automated and hands of experience
but gives the least control.

<!-- TODO: needs human review -->

If someone else pushed first, e.g., from another machine or the hub,
`calkit save` merges their changes in and pushes again,
leaving stages that ran on both sides to rerun.
If you both changed the same lines of a file,
it stops and names the file;
keep what should stay between the `<<<<<<<` and `>>>>>>>` marks,
delete the marks, then run `calkit merge --continue`.
`calkit run --save` merges before running, so the run includes their
changes.

Options:

- `[PATHS]...`: Specify a list of paths to save. Not required if `--all` is
  specified.
- `--all`, `-a`: Save all paths.
- `--to`, `-t`: Manually specify `git` or `dvc` as the tracking mechanism.
- `--message`, `-m`: Specify a commit message. If omitted, the user will be
  prompted for one.
- `--no-push`: Do not push after committing.

### `sync`

<!-- TODO: needs human review -->

`calkit sync` makes the project the same everywhere it can be edited:
on Git and DVC remotes, in [Google Docs](google-workspace.md#editing-a-document-in-the-project-too),
and on [Overleaf](overleaf.md).
It:

1. Commits edits to files synced with Google Docs.
2. Pulls from Git and DVC.
3. Merges in edits made in Google Docs and on Overleaf,
   and sends them the project's.
4. Pushes to Git and DVC.

What isn't set up is skipped.
It doesn't update results,
so a document that shows out-of-date ones isn't sent.
A paper changed on Overleaf is rebuilt, though, so its PDF matches.
[Imports](provenance.md) aren't updated either;
they only change when asked to, with `calkit sync import`.

To only sync one file or folder, give its path:

```sh
calkit sync docs/methods.md
```

To see which synced documents and folders have edits first:

```sh
calkit status -c syncs
```

`calkit status` shows this too, but only checks for new edits on Google Docs
and Overleaf every five minutes.

One system can also be synced on its own:

- `calkit sync git`: sync files stored in Git by pulling and then pushing.
- `calkit sync dvc`: sync files stored in DVC by pulling and then pushing.
- `calkit sync overleaf`: sync folders linked to Overleaf projects.

### `add`

`calkit add` will add a file to the repo "staging area,"
which sets it up to be committed.
Calkit will determine based on its type and size if it should be tracked
with Git or DVC and act accordingly.

<!-- TODO: needs human review -->

Figures, i.e., PNG, JPEG, PDF, and SVG files, go in Git unless they're over
1 MB, so a clone has them.
If a figure stored in Git grows past that,
`calkit save` asks to move it to DVC.

<!-- TODO: needs human review -->

Office documents, e.g., `.docx`, `.xlsx`, and `.pptx` files, go in DVC,
since each saved version would stay in Git's history at about full size.
A directory headed for Git is sorted file by file,
so a slide deck in a folder of notes still goes to DVC.
The lock files Office (`~$*`) and LibreOffice (`.~lock.*#`) keep
beside an open document are ignored rather than added,
along with other files Calkit ignores automatically,
unless `--no-auto-ignore` is passed.

Options:

- `--to`, `-t`: Manually specify `git`, `dvc`, or `dvc-zip` as the tracking
  mechanism.
- `--commit-message`, `-m`: Create a commit after adding
  and use the provided message.
- `--auto-commit-message`, `-M`: Commit with an automatically-generated message.
  Only compatible when adding one path.
- `--push`: Push to the Git or DVC remote after committing.

<!-- TODO: needs human review -->

### `rename path`

`calkit rename path`, or `calkit mv` for short,
moves or renames a file or folder,
along with everything in the project that refers to it.
It's moved with Git or DVC if either tracks it,
and its paths are updated in `calkit.yaml`,
e.g., in stages' scripts, inputs, and outputs,
figures, datasets, publications, and the showcase,
and in the LaTeX documents stages build,
e.g., in `\ckfigure`, `\ckvalue`, `\includegraphics`, and `\input`.
For example, to rename a paper:

```sh
calkit mv paper/paper.tex paper/main.tex
```

This also moves `paper/paper.pdf` to `paper/main.pdf`,
since that's where the paper is built now.
The changes are committed, unless `--no-commit` is passed.

Code that refers to it isn't changed,
e.g., a script that reads it, or a stage's command,
so Calkit says where it found the path, to check by hand,
as it does for other files that mention it, e.g., docs.
A stage's own outputs are written by its code,
so moving one takes `--force`,
and changing the code to write it where it's moved.

Stages that use what moved run again the next time the pipeline runs.

A [subproject](subprojects.md#renaming-a-subproject) is renamed by moving
its folder, or with `calkit rename subproject`.

Options:

- `--dry-run`: Show what would change without changing anything.
- `--force`, `-f`: Move it even if a stage writes it; its code must be
  changed by hand.
- `--no-commit`: Don't commit the changes.

Stages and environments can be renamed too,
with `calkit rename stage` and `calkit rename environment`;
see [Renaming a stage](pipeline/index.md#renaming-a-stage)
and [Renaming an environment](environments.md#renaming-an-environment).

## Merging branches

Calkit keeps a record of each pipeline stage's last run,
in `dvc.lock` and `.calkit/stage-runs.json`.
When you and a collaborator both run the pipeline,
e.g., on different branches,
Git can report conflicts in these files when you merge,
since it merges them line by line,
or mix lines from two runs into a record neither of you made.

Calkit merges them one stage at a time instead.
To merge a branch into the current one, run:

```sh
calkit merge other-branch
```

A stage that only ran on one side keeps that side's results,
with no questions asked.
For a stage that ran on both sides,
Calkit shows when each side ran it and which inputs differ,
and asks which to keep:

- **Ours**: the results from the current branch.
- **Theirs**: the results from the branch being merged in.
- **Rerun**: neither, so `calkit run` runs the stage again.

The choice applies to everything the stage produced,
so its outputs and its records always agree.
If a stage's inputs changed on both sides,
e.g., you both edited its script,
the merged inputs match neither run,
so it will rerun either way.

<!-- TODO: needs human review -->

For a stage that [detects its inputs](pipeline/index.md#detecting-inputs),
what it found isn't asked about or left in conflict:
if it changed on both sides,
the next `calkit run` detects again from the merged files.

Choices can also be given up front:

```sh
calkit merge other-branch --theirs fit-model --rerun make-figures
calkit merge other-branch --prefer theirs
```

To combine the branch's changes into a single commit, add `--squash`.

If other files conflict, e.g., a script you both edited,
Calkit stops so you can resolve them.
Then run `calkit merge --continue` to finish,
or `calkit merge --abort` to go back to where you started.

### Conflicts from `git pull` and other tools

A merge started some other way, e.g., by `git pull` or your editor,
can leave these files in conflict too,
and `calkit status` and `calkit pull` will say so.
To resolve them, run:

```sh
calkit fix merge-conflicts
```

It takes the same choices as `calkit merge`,
and says how to finish, e.g., with `calkit merge --continue`.

<!-- prettier-ignore -->
!!! tip

    Running the pipeline, or cloning or pulling with Calkit, sets Git up
    to merge these files one stage at a time on its own,
    so most merges won't conflict in them at all.
    Only stages that ran on both sides need a choice.

## Line endings across platforms

Windows writes CRLF line endings where macOS and Linux write LF, and Git
rewrites text files on checkout to match when `core.autocrlf` is on, which
is the default for Git for Windows. DVC hashes files as they are on disk,
so the same file can hash differently on two machines, and a stage nobody
touched reads as stale.

Calkit handles its own generated files. When a project has an environment
that writes a lock file, compiling the pipeline adds a managed block to
`.gitattributes` pinning everything under `.calkit` to LF, which holds
whatever `core.autocrlf` is set to, other than copies of your own files,
i.e., frozen figures and internal releases, which are kept as they are.
Nothing to do.

Files your project commits itself are a different matter, and worth
thinking about if you collaborate across platforms---a text file that is
also a stage dependency, or an output stored in Git, has the same problem.
`calkit init` and `calkit new project` pin them, adding rules to the start
of `.gitattributes` that check text files out with LF on every platform
(and batch files with CRLF, which `cmd.exe` needs). For a project created
before that, or another way, `calkit check repro` lists the files whose
line endings Git doesn't pin, and `calkit run` warns when the checkout it's
running in has CRLF where Git has LF in any of them, which is what makes
stages rerun. To pin them:

```sh
calkit fix line-endings
git commit -m "Pin line endings" .gitattributes
```

This adds the same rules, unless `.gitattributes` already sets `eol` for
every file, and rewrites any file in this checkout whose line endings
don't match, keeping uncommitted changes. Otherwise a checkout made before
the rules keeps its CRLF files, and Git shows each as modified, with an
empty diff, until it's checked out again. No committed file changes:
`text=auto` leaves binary files alone, and also files committed with CRLF,
which are checked out the same on every platform already, so there's
nothing to renormalize.

A [submodule](https://git-scm.com/book/en/v2/Git-Tools-Submodules) is its
own repo, so the project's `.gitattributes` doesn't reach it, and a stage
that uses its files has the same problem. `calkit fix line-endings` and
`calkit clone` turn off `core.autocrlf` in this clone of each submodule
that doesn't pin its own line endings, so its files have the bytes it
committed, on every platform, and its own attributes still apply. That's
for this clone only, so other clones need the same, which `calkit run`
warns about. To pin it for every clone, and for projects that use it
without Calkit, commit `* text=auto eol=lf` to the submodule's own
`.gitattributes`. DVC's
[guide to running on Windows](https://doc.dvc.org/user-guide/how-to/run-dvc-on-windows)
covers the options in more depth.

<!-- prettier-ignore -->
!!! note

    Adding a `.gitattributes` rule to a repository that already has CRLF
    files committed makes Git renormalize them on the next checkout, so
    expect one commit's worth of churn as they settle.

## Large folders of many small files

DVC is designed to track individual files efficiently,
but some workflows produce directories containing many small files,
e.g., a simulation that writes thousands of timestep output files.
Tracking each file individually in DVC creates overhead and slows down
transfers significantly.

For these cases, Calkit supports a `dvc-zip` storage mode,
where the entire directory is zipped into a single archive,
tracked by DVC, and automatically unzipped to its workspace location
as needed.
Calkit will automatically detect a directory as a `dvc-zip` candidate
when it contains at least 10 files, exceeds the DVC size threshold,
and has a small average file size (under 10 MB per file).
You can also specify it explicitly:

```sh
calkit add my-output-folder --to dvc-zip
```

The zip archive is stored in `.calkit/zip/` and tracked by DVC.
The workspace directory is gitignored and kept out of DVC,
so only the zip moves between machines.
After a `calkit pull` or `calkit clone`,
the directory is automatically unzipped to its original location.

`dvc-zip` can also be used as the storage type for a pipeline stage output
in `calkit.yaml`:

```yaml
pipeline:
  stages:
    my-stage:
      kind: python-script
      script_path: run.py
      environment: main
      outputs:
        - path: results
          storage: dvc-zip
```

## Moving files between Git and DVC

If a file is stored in Git and it would be better in DVC,
e.g., because it's large and its changes are starting to make the
repo expensive to clone or download,
its storage location can be changed with:

```sh
calkit update path-storage
```

Note that this will not clean out all the previous versions stored in
Git.
That can be achieved with
[git-filter-repo](https://github.com/newren/git-filter-repo).
Likewise, old versions of files kept in DVC will still live in the local
and remote caches.
These can be managed with DVC's garbage collection functionality,
accessible at `calkit dvc gc`.

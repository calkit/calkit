# CLI reference

<!-- prettier-ignore -->
!!! note
    `ck` is an abbreviated alias for the `calkit` executable.
    All `calkit` commands can be run as `ck` instead, e.g., `ck save -am "..."`.

## Top-level commands

| Command                                          | Description                                                                                                  |
| ------------------------------------------------ | ------------------------------------------------------------------------------------------------------------ |
| [`init`](#top-command-init)                      | Initialize the current working directory.                                                                    |
| [`clone`](#top-command-clone)                    | Clone or download a copy of a project.                                                                       |
| [`status\|st`](#top-command-status-st)           | View status (project, version control, syncs, and/or pipeline).                                              |
| [`diff`](#top-command-diff)                      | Get a unified Git and DVC diff.                                                                              |
| [`add`](#top-command-add)                        | Add paths to the repo.                                                                                       |
| [`commit`](#top-command-commit)                  | Commit a change to the repo.                                                                                 |
| [`save\|sv`](#top-command-save-sv)               | Save paths by committing and pushing.                                                                        |
| [`pull`](#top-command-pull)                      | Pull with Git and DVC, and check whether Google files the pipeline exports were edited.                      |
| [`push`](#top-command-push)                      | Push to Git, DVC, and any Docker registries.                                                                 |
| [`ignore`](#top-command-ignore)                  | Ignore a file, i.e., keep it out of version control.                                                         |
| [`run`](#top-command-run)                        | Check requirements and run the pipeline.                                                                     |
| [`manual-step`](#top-command-manual-step)        | Execute a manual step.                                                                                       |
| [`xenv\|runenv`](#top-command-xenv-runenv)       | Execute a command in an environment.                                                                         |
| [`shell`](#top-command-shell)                    | Open a shell with an environment activated.                                                                  |
| [`install`](#top-command-install)                | Install a registered native dependency (e.g., pixi, uv) via its upstream installer for the current platform. |
| [`xproc\|runproc`](#top-command-xproc-runproc)   | Execute a procedure.                                                                                         |
| [`calc`](#top-command-calc)                      | Run a project's calculation.                                                                                 |
| [`set-env-var`](#top-command-set-env-var)        | Set an environmental variable for the project in its '.env' file.                                            |
| [`upgrade`](#top-command-upgrade)                | Upgrade Calkit.                                                                                              |
| [`switch-branch`](#top-command-switch-branch)    | Switch to a different branch.                                                                                |
| [`merge`](#top-command-merge)                    | Merge a branch, resolving dvc.lock and stage run records per stage.                                          |
| [`stash`](#top-command-stash)                    | Stash workspace changes, including DVC-tracked data, or bring them back.                                     |
| [`dvc`](#top-command-dvc)                        | Run a command with the DVC CLI.                                                                              |
| [`jupyter`](#top-command-jupyter)                | Run a command with the Jupyter CLI.                                                                          |
| [`map-paths`](#top-command-map-paths)            | Map paths in a project.                                                                                      |
| [`xr`](#top-command-xr)                          | Execute a command and if successful, record in the pipeline.                                                 |
| [`config`](#command-group-config)                | Configure Calkit.                                                                                            |
| [`new\|create`](#command-group-new-create)       | Create a new Calkit object.                                                                                  |
| [`delete\|rm`](#command-group-delete-rm)         | Delete a Calkit object.                                                                                      |
| [`rename\|mv`](#command-group-rename-mv)         | Rename or move something, updating what refers to it, e.g., 'calkit mv old.csv new.csv'.                     |
| [`notebooks\|nb`](#command-group-notebooks-nb)   | Work with computational notebooks.                                                                           |
| [`list\|ls`](#command-group-list-ls)             | List Calkit objects.                                                                                         |
| [`show`](#command-group-show)                    | Show Calkit objects.                                                                                         |
| [`describe\|desc`](#command-group-describe-desc) | Describe things.                                                                                             |
| [`import`](#command-group-import)                | Import objects.                                                                                              |
| [`office`](#command-group-office)                | Work with Microsoft Office.                                                                                  |
| [`open`](#command-group-open)                    | Open things.                                                                                                 |
| [`browser-link`](#command-group-browser-link)    | Link the browser extension to Calkit on this machine.                                                        |
| [`export`](#command-group-export)                | Export data and artifacts from various applications.                                                         |
| [`update`](#command-group-update)                | Update objects.                                                                                              |
| [`check`](#command-group-check)                  | Check things.                                                                                                |
| [`fix`](#command-group-fix)                      | Fix things.                                                                                                  |
| [`latex\|tex`](#command-group-latex-tex)         | Work with LaTeX.                                                                                             |
| [`quarto`](#command-group-quarto)                | Work with Quarto.                                                                                            |
| [`overleaf\|ol`](#command-group-overleaf-ol)     | Interact with Overleaf.                                                                                      |
| [`hub\|cloud`](#command-group-hub-cloud)         | Interact with a Calkit hub.                                                                                  |
| [`scheduler\|sch`](#command-group-scheduler-sch) | Work with a job scheduler (SLURM or PBS).                                                                    |
| [`sync`](#command-group-sync)                    | Sync with external systems.                                                                                  |

## Top-level command details

<a id="top-command-init"></a>

### `calkit init`

Initialize the current working directory.

Usage:

```text
calkit init [OPTIONS]
```

Options:

| Option          | Type    | Required | Default | Description                                               |
| --------------- | ------- | -------- | ------- | --------------------------------------------------------- |
| `--force`, `-f` | boolean | no       | False   | Re-initialize even if the project is already initialized. |
| `--no-commit`   | boolean | no       | False   | Stage the initial files rather than committing them.      |

<a id="top-command-clone"></a>

### `calkit clone`

Clone or download a copy of a project.

Usage:

```text
calkit clone [OPTIONS] URL [LOCATION]
```

Arguments:

| Argument   | Type | Required | Default | Description                                                                                                                   |
| ---------- | ---- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `url`      | str  | yes      |         | Project as OWNER/NAME, or HUB/OWNER/NAME for one on another hub, e.g., calkit.example.edu/someone/my-proj, or a Git repo URL. |
| `location` | str  | no       |         | Location to clone to (default will be ./{repo_name})                                                                          |

Options:

| Option               | Type    | Required | Default | Description                                                                                            |
| -------------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------------------------------ |
| `--ssh`, `--https`   | boolean | no       |         | Use SSH or HTTPS with Git. Defaults to SSH for GitHub if it's set up, i.e., GitHub accepts a key here. |
| `--hub`              | str     | no       |         | URL of the project's hub, e.g., https://calkit.example.edu. Defaults to calkit.io.                     |
| `--no-config-remote` | boolean | no       | False   | Do not automatically configure Calkit DVC remote.                                                      |
| `--no-dvc-pull`      | boolean | no       | False   | Do not pull DVC objects.                                                                               |
| `--no-recursive`     | boolean | no       | False   | Do not recursively clone submodules.                                                                   |

<a id="top-command-status-st"></a>

### `calkit status|st`

View status (project, version control, syncs, and/or pipeline).

Usage:

```text
calkit status|st [OPTIONS] [TARGETS...]
```

Arguments:

| Argument  | Type      | Required | Default | Description                                                                            |
| --------- | --------- | -------- | ------- | -------------------------------------------------------------------------------------- |
| `targets` | list[str] | no       |         | Optional targets to check status for. These may be pipeline stage names or repo paths. |

Options:

| Option             | Type      | Required | Default | Description                                                                                                                                                                                                                                                                                                  |
| ------------------ | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `--category`, `-c` | list[str] | no       |         | Status categories to show: project, questions, git, dvc, pipeline, syncs, or imports. By default, all but imports are shown, since checking imports asks each one's source. Naming syncs asks each system for new edits, which is otherwise done at most every few minutes. Can be specified multiple times. |
| `--no-env-check`   | boolean   | no       | False   | Skip environment checks. Note that this may produce an inaccurate pipeline status if materialized environments have changed.                                                                                                                                                                                 |
| `--json`           | boolean   | no       | False   | Output status as JSON.                                                                                                                                                                                                                                                                                       |

<a id="top-command-diff"></a>

### `calkit diff`

Get a unified Git and DVC diff.

Usage:

```text
calkit diff [OPTIONS]
```

Options:

| Option     | Type    | Required | Default | Description                             |
| ---------- | ------- | -------- | ------- | --------------------------------------- |
| `--staged` | boolean | no       | False   | Show a diff from files staged with Git. |

<a id="top-command-add"></a>

### `calkit add`

Add paths to the repo.

Code will be added to Git and data will be added to DVC.

Note: This will enable the 'autostage' feature of DVC, automatically adding any .dvc files to Git when adding to DVC.

Usage:

```text
calkit add [OPTIONS] PATHS...
```

Arguments:

| Argument | Type      | Required | Default | Description |
| -------- | --------- | -------- | ------- | ----------- |
| `paths`  | list[str] | yes      |         |             |

Options:

| Option                   | Type    | Required | Default | Description                                                                        |
| ------------------------ | ------- | -------- | ------- | ---------------------------------------------------------------------------------- |
| `--existing`, `-e`       | boolean | no       | False   | Only add files that already exist in the repo, i.e., don't add any untracked ones. |
| `-m`, `--commit-message` | str     | no       |         | Automatically commit and use this as a message.                                    |
| `--auto-message`, `-M`   | boolean | no       | False   | Commit with an automatically-generated message.                                    |
| `--no-auto-ignore`       | boolean | no       | False   | Disable auto-ignore.                                                               |
| `--push`                 | boolean | no       | False   | Push after committing.                                                             |
| `--to`, `-t`             | str     | no       |         | System with which to add (git, dvc, or dvc-zip).                                   |
| `--dry-run`, `--dry`     | boolean | no       | False   | Show what would be added without actually adding it.                               |

<a id="top-command-commit"></a>

### `calkit commit`

Commit a change to the repo.

Usage:

```text
calkit commit [OPTIONS] [PATHS...]
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                                          |
| -------- | --------- | -------- | ------- | ---------------------------------------------------------------------------------------------------- |
| `paths`  | list[str] | no       |         | Paths to commit. If not provided, will default to any changed files that have been added previously. |

Options:

| Option                        | Type    | Required | Default | Description                                |
| ----------------------------- | ------- | -------- | ------- | ------------------------------------------ |
| `--all`, `-a`                 | boolean | no       | False   | Automatically stage all changed files.     |
| `--message`, `-m`             | str     | no       |         | Commit message.                            |
| `--auto-commit-message`, `-M` | boolean | no       | False   | Automatically generate a commit message.   |
| `--push`                      | boolean | no       | False   | Push to both Git and DVC after committing. |
| `--verbose`                   | boolean | no       | False   | Print verbose output.                      |

<a id="top-command-save-sv"></a>

### `calkit save|sv`

Save paths by committing and pushing.

This is essentially git/dvc add, commit, and push in one step.

Usage:

```text
calkit save|sv [OPTIONS] [PATHS...]
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                                                  |
| -------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------ |
| `paths`  | list[str] | no       |         | Paths to add and commit. If not provided, will default to any changed files that have been added previously. |

Options:

| Option                 | Type      | Required | Default | Description                                                                             |
| ---------------------- | --------- | -------- | ------- | --------------------------------------------------------------------------------------- |
| `--all`, `-a`          | boolean   | no       | False   | Save all, automatically handling staging and ignoring.                                  |
| `--existing`, `-e`     | boolean   | no       | False   | Only save files that already exist in the repo, i.e., don't automatically add new ones. |
| `--message`, `-m`      | str       | no       |         | Commit message.                                                                         |
| `--auto-message`, `-M` | boolean   | no       | False   | Commit with an automatically-generated message.                                         |
| `--to`, `-t`           | str       | no       |         | System with which to add (git or dvc).                                                  |
| `--no-push`            | boolean   | no       | False   | Do not push to Git and DVC after committing.                                            |
| `--git-push`           | list[str] | no       |         | Additional Git args to pass when pushing.                                               |
| `--dvc-push`           | list[str] | no       |         | Additional DVC args to pass when pushing.                                               |
| `--no-recursive`       | boolean   | no       | False   | Do not push to submodules.                                                              |
| `--overleaf`, `-O`     | boolean   | no       | False   | Sync with Overleaf after saving.                                                        |
| `--verbose`, `-v`      | boolean   | no       | False   | Print verbose output.                                                                   |
| `--dry-run`, `--dry`   | boolean   | no       | False   | Show what would be saved without actually saving it.                                    |

<a id="top-command-pull"></a>

### `calkit pull`

Pull with Git and DVC, and check whether Google files the pipeline exports were edited.

Usage:

```text
calkit pull [OPTIONS] [TARGETS...]
```

Arguments:

| Argument  | Type      | Required | Default | Description                                                                                                              |
| --------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------ |
| `targets` | list[str] | no       |         | What to pull: 'git', 'dvc', 'google' (whether Google files the pipeline exports were edited), or 'all'. Defaults to all. |

Options:

| Option            | Type      | Required | Default | Description                                        |
| ----------------- | --------- | -------- | ------- | -------------------------------------------------- |
| `--no-check-auth` | boolean   | no       | False   |                                                    |
| `--no-dvc`        | boolean   | no       | False   | Do not pull from DVC.                              |
| `--no-git`        | boolean   | no       | False   | Do not pull from Git.                              |
| `--git-arg`       | list[str] | no       |         | Additional Git args.                               |
| `--dvc-arg`       | list[str] | no       |         | Additional DVC args.                               |
| `--force`, `-f`   | boolean   | no       | False   | Force pull, potentially overwriting local changes. |
| `--no-recursive`  | boolean   | no       | False   | Do not recursively pull from submodules.           |

<a id="top-command-push"></a>

### `calkit push`

Push to Git, DVC, and any Docker registries.

Usage:

```text
calkit push [OPTIONS] [TARGETS...]
```

Arguments:

| Argument  | Type      | Required | Default | Description                                                      |
| --------- | --------- | -------- | ------- | ---------------------------------------------------------------- |
| `targets` | list[str] | no       |         | What to push: 'git', 'dvc', 'docker', or 'all'. Defaults to all. |

Options:

| Option            | Type      | Required | Default | Description                                    |
| ----------------- | --------- | -------- | ------- | ---------------------------------------------- |
| `--no-check-auth` | boolean   | no       | False   | Do not check DVC remote authentication.        |
| `--no-dvc`        | boolean   | no       | False   | Do not push to DVC remotes.                    |
| `--no-git`        | boolean   | no       | False   | Do not push to Git remote.                     |
| `--git-arg`       | list[str] | no       |         | Additional Git args.                           |
| `--dvc-arg`       | list[str] | no       |         | Additional DVC args.                           |
| `--no-docker`     | boolean   | no       | False   | Do not push Docker images to their registries. |
| `--no-recursive`  | boolean   | no       | False   | Do not push to submodules.                     |

<a id="top-command-ignore"></a>

### `calkit ignore`

Ignore a file, i.e., keep it out of version control.

Usage:

```text
calkit ignore [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description     |
| -------- | ---- | -------- | ------- | --------------- |
| `path`   | str  | yes      |         | Path to ignore. |

Options:

| Option        | Type    | Required | Default | Description                          |
| ------------- | ------- | -------- | ------- | ------------------------------------ |
| `--no-commit` | boolean | no       | False   | Do not commit changes to .gitignore. |

<a id="top-command-run"></a>

### `calkit run`

Check requirements and run the pipeline.

Usage:

```text
calkit run [OPTIONS] [TARGETS...]
```

Arguments:

| Argument  | Type      | Required | Default | Description    |
| --------- | --------- | -------- | ------- | -------------- |
| `targets` | list[str] | no       |         | Stages to run. |

Options:

| Option                   | Type      | Required | Default | Description                                                                                                                                  |
| ------------------------ | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `-q`, `--quiet`          | boolean   | no       | False   | Be quiet.                                                                                                                                    |
| `-v`, `--verbose`        | boolean   | no       | False   | Print verbose output.                                                                                                                        |
| `-f`, `--force`          | boolean   | no       | False   | Run even if stages or inputs have not changed.                                                                                               |
| `-i`, `--interactive`    | boolean   | no       | False   | Ask for confirmation before running each stage.                                                                                              |
| `-s`, `--single-item`    | boolean   | no       | False   | Run only a single stage without any dependents.                                                                                              |
| `-p`, `--pipeline`       | str       | no       |         |                                                                                                                                              |
| `-P`, `--all-pipelines`  | boolean   | no       | False   | Run all pipelines in the repo.                                                                                                               |
| `-R`, `--recursive`      | boolean   | no       | False   | Run pipelines in subdirectories.                                                                                                             |
| `--downstream`           | list[str] | no       |         | Start from the specified stage and run all downstream.                                                                                       |
| `--force-downstream`     | boolean   | no       | False   | Force downstream stages to run even if they are still up-to-date.                                                                            |
| `--pull`                 | boolean   | no       | False   | Try automatically pulling missing data.                                                                                                      |
| `--allow-missing`        | boolean   | no       | False   | Skip stages with missing data.                                                                                                               |
| `--dry`, `--dry-run`     | boolean   | no       | False   | Only print commands that would execute.                                                                                                      |
| `--keep-going`, `-k`     | boolean   | no       | False   | Continue executing, skipping stages with failed inputs from other stages.                                                                    |
| `--ignore-errors`        | boolean   | no       | False   | Ignore errors from stages.                                                                                                                   |
| `--glob`                 | boolean   | no       | False   | Match stages with glob-style patterns.                                                                                                       |
| `--no-commit`            | boolean   | no       | False   | Do not save to the run cache.                                                                                                                |
| `--no-run-cache`         | boolean   | no       | False   | Ignore the run cache.                                                                                                                        |
| `--log`, `-l`            | boolean   | no       | False   | Log the run and system information.                                                                                                          |
| `--save`, `-S`           | boolean   | no       | False   | Save the project after running.                                                                                                              |
| `--save-message`, `-m`   | str       | no       |         | Commit message for saving.                                                                                                                   |
| `--input`, `--dep`       | list[str] | no       |         | Run stages that depend on given input dependency path.                                                                                       |
| `--output`, `--out`      | list[str] | no       |         | Run stages that produce the given output path.                                                                                               |
| `--overleaf`, `-O`       | boolean   | no       | False   | Sync with Overleaf before and after running.                                                                                                 |
| `--no-push`              | boolean   | no       | False   | Do not push to Git and DVC after saving.                                                                                                     |
| `--mock-scheduler`, `-K` | boolean   | no       | False   | Run job-scheduler (SLURM/PBS) stages locally instead of submitting them to a real scheduler.                                                 |
| `--strict`               | boolean   | no       | False   | Fail if an out-of-date stage can't run on this machine rather than skipping it, e.g., in CI for a project whose stages should all run there. |
| `--skip`                 | list[str] | no       |         | Skip stage, keeping its outputs, e.g., a scheduled one in CI for pull requests.                                                              |

<a id="top-command-manual-step"></a>

### `calkit manual-step`

Execute a manual step.

Usage:

```text
calkit manual-step [OPTIONS]
```

Options:

| Option            | Type      | Required | Default | Description                                                           |
| ----------------- | --------- | -------- | ------- | --------------------------------------------------------------------- |
| `--message`, `-m` | str       | yes      |         | Message to display as a prompt.                                       |
| `--cmd`           | str       | no       |         | Command to run.                                                       |
| `--app`           | str       | no       |         | App to open, e.g., 'Inkscape'.                                        |
| `--open`          | str       | no       |         | File to open with the app.                                            |
| `--output`, `-o`  | list[str] | no       |         | File the step writes, which must change for it to be considered done. |
| `--show-stdout`   | boolean   | no       | False   | Show stdout.                                                          |
| `--show-stderr`   | boolean   | no       | False   | Show stderr.                                                          |

<a id="top-command-xenv-runenv"></a>

### `calkit xenv|runenv`

Execute a command in an environment.

Usage:

```text
calkit xenv|runenv [OPTIONS] CMD...
```

Arguments:

| Argument | Type      | Required | Default | Description                        |
| -------- | --------- | -------- | ------- | ---------------------------------- |
| `cmd`    | list[str] | yes      |         | Command to run in the environment. |

Options:

| Option             | Type      | Required | Default | Description                                                                                                                                                                                                                         |
| ------------------ | --------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`     | str       | no       |         | Environment name in which to run. Only necessary if there are multiple in this project and path is not provided.                                                                                                                    |
| `--env-path`, `-p` | str       | no       |         | Path of spec of environment in which to run. Will be added to the project if it doesn't exist.                                                                                                                                      |
| `--wdir`           | str       | no       |         | Directory to run the command in (default: current). The environment is always the nearest calkit.yaml's.                                                                                                                            |
| `--no-check`       | boolean   | no       | False   | Don't check the environment is valid before running in it.                                                                                                                                                                          |
| `--relaxed`        | boolean   | no       | False   | Check the environment in a relaxed way, if applicable.                                                                                                                                                                              |
| `--setup`          | list[str] | no       |         | Shell command to run before the command, in the same shell (repeat for multiple). A pipeline stage gets these from its own 'setup' and its environment's 'default_setup', already combined when the pipeline is compiled.           |
| `--setup-file`     | str       | no       |         | Path to a JSON list of setup commands, used instead of --setup. This is what a compiled pipeline stage carries, since a path survives being parsed by cmd.exe on Windows and by a POSIX shell elsewhere, and quoted commands don't. |
| `--env-var`        | list[str] | no       |         | Environmental variable to set for the command, as KEY=VALUE. Can be given multiple times. Set in the process the command runs in, and passed into a container for an environment that runs in one.                                  |
| `--verbose`, `-v`  | boolean   | no       | False   | Print verbose output.                                                                                                                                                                                                               |

<a id="top-command-shell"></a>

### `calkit shell`

Open a shell with an environment activated.

The environment is checked, and created if it doesn't exist yet, as `calkit xenv` does. In the shell, its programs come first on PATH, and the prompt starts with its name. Run `exit` to leave.

Conda, uv, venv, and Pixi environments open in a shell on this machine, and a Docker environment in its container's shell.

Usage:

```text
calkit shell [OPTIONS]
```

Options:

| Option                | Type    | Required | Default | Description                                                                                                 |
| --------------------- | ------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------- |
| `--environment`, `-e` | str     | no       |         | Environment to activate in the shell. There's no default.                                                   |
| `--shell`             | str     | no       |         | Shell to open, e.g., bash, zsh, fish, pwsh, or cmd. Defaults to the one in SHELL, or PowerShell on Windows. |
| `--no-check`          | boolean | no       | False   | Don't check the environment is valid before opening it.                                                     |
| `--verbose`, `-v`     | boolean | no       | False   | Print verbose output.                                                                                       |

<a id="top-command-install"></a>

### `calkit install`

Install a registered native dependency (e.g., pixi, uv) via its upstream installer for the current platform. For a coding agent (claude, codex, opencode), also add Calkit's plugin.

Usage:

```text
calkit install [OPTIONS] NAME
```

Arguments:

| Argument | Type | Required | Default | Description                                        |
| -------- | ---- | -------- | ------- | -------------------------------------------------- |
| `name`   | str  | yes      |         | The app to install (e.g., 'pixi', 'uv', 'claude'). |

Options:

| Option        | Type    | Required | Default | Description                                           |
| ------------- | ------- | -------- | ------- | ----------------------------------------------------- |
| `--yes`, `-y` | boolean | no       | False   | Skip the confirmation prompt and install immediately. |

<a id="top-command-xproc-runproc"></a>

### `calkit xproc|runproc`

Execute a procedure.

Usage:

```text
calkit xproc|runproc [OPTIONS] NAME
```

Arguments:

| Argument | Type | Required | Default | Description                |
| -------- | ---- | -------- | ------- | -------------------------- |
| `name`   | str  | yes      |         | The name of the procedure. |

Options:

| Option        | Type    | Required | Default | Description                      |
| ------------- | ------- | -------- | ------- | -------------------------------- |
| `--no-commit` | boolean | no       | False   | Do not commit after each action. |

<a id="top-command-calc"></a>

### `calkit calc`

Run a project's calculation.

Usage:

```text
calkit calc [OPTIONS] NAME
```

Arguments:

| Argument | Type | Required | Default | Description       |
| -------- | ---- | -------- | ------- | ----------------- |
| `name`   | str  | yes      |         | Calculation name. |

Options:

| Option          | Type      | Required | Default | Description                               |
| --------------- | --------- | -------- | ------- | ----------------------------------------- |
| `--input`, `-i` | list[str] | no       |         | Inputs defined like x=1 (with no spaces.) |
| `--no-format`   | boolean   | no       | False   | Do not format output before printing      |

<a id="top-command-set-env-var"></a>

### `calkit set-env-var`

Set an environmental variable for the project in its '.env' file.

Usage:

```text
calkit set-env-var NAME VALUE
```

Arguments:

| Argument | Type | Required | Default | Description            |
| -------- | ---- | -------- | ------- | ---------------------- |
| `name`   | str  | yes      |         | Name of the variable.  |
| `value`  | str  | yes      |         | Value of the variable. |

<a id="top-command-upgrade"></a>

### `calkit upgrade`

Upgrade Calkit.

A dev (editable) install is updated from the branch it's on, as with 'calkit dev upgrade'.

Usage:

```text
calkit upgrade [OPTIONS]
```

Options:

| Option     | Type    | Required | Default | Description                   |
| ---------- | ------- | -------- | ------- | ----------------------------- |
| `--skills` | boolean | no       | False   | Upgrade agent skills as well. |

<a id="top-command-switch-branch"></a>

### `calkit switch-branch`

Switch to a different branch.

Usage:

```text
calkit switch-branch NAME
```

Arguments:

| Argument | Type | Required | Default | Description  |
| -------- | ---- | -------- | ------- | ------------ |
| `name`   | str  | yes      |         | Branch name. |

<a id="top-command-merge"></a>

### `calkit merge`

Merge a branch, resolving dvc.lock and stage run records per stage.

A stage changed on both sides needs a choice: ours, theirs, or rerun, which also decides its run record and Git-tracked outputs. DVC-tracked outputs are checked out to match afterwards. Other conflicts are left to resolve before 'calkit merge --continue'.

Usage:

```text
calkit merge [OPTIONS] [BRANCH]
```

Arguments:

| Argument | Type | Required | Default | Description                                     |
| -------- | ---- | -------- | ------- | ----------------------------------------------- |
| `branch` | str  | no       |         | Branch or commit to merge into the current one. |

Options:

| Option            | Type      | Required | Default | Description                                                                  |
| ----------------- | --------- | -------- | ------- | ---------------------------------------------------------------------------- |
| `--continue`      | boolean   | no       | False   | Finish a merge stopped by conflicts.                                         |
| `--abort`         | boolean   | no       | False   | Abort the merge in progress.                                                 |
| `--squash`        | boolean   | no       | False   | Combine the branch's changes into one commit.                                |
| `--message`, `-m` | str       | no       |         | Commit message (default: Git's for the merge or squash).                     |
| `--ours`, `-o`    | list[str] | no       |         | Keep our side of this stage (repeatable).                                    |
| `--theirs`, `-t`  | list[str] | no       |         | Keep their side of this stage (repeatable).                                  |
| `--rerun`, `-r`   | list[str] | no       |         | Keep neither side of this stage, so it reruns (repeatable).                  |
| `--prefer`        | str       | no       |         | Choice for every other stage changed on both sides (ours, theirs, or rerun). |
| `--git-arg`       | list[str] | no       |         | Additional Git merge args.                                                   |

<a id="top-command-stash"></a>

### `calkit stash`

Stash workspace changes, including DVC-tracked data, or bring them back.

Stashing commits changed DVC-tracked data to the DVC cache, including zipped folders, so the Git stash holds pointers to it, then checks out the committed data. Popping restores the stash and checks out the data it points to.

Usage:

```text
calkit stash [OPTIONS] [ACTION]
```

Arguments:

| Argument | Type | Required | Default | Description                                                                                  |
| -------- | ---- | -------- | ------- | -------------------------------------------------------------------------------------------- |
| `action` | str  | no       | push    | 'push' to stash changes, which is the default, or 'pop' to bring back the most recent stash. |

Options:

| Option            | Type    | Required | Default | Description                          |
| ----------------- | ------- | -------- | ------- | ------------------------------------ |
| `--message`, `-m` | str     | no       |         | A message to stash the changes with. |
| `--pop`           | boolean | no       | False   | Same as 'calkit stash pop'.          |

<a id="top-command-dvc"></a>

### `calkit dvc`

Run a command with the DVC CLI.

Useful if Calkit is installed as a tool, e.g., with `uv tool` or `pipx`, and DVC is not installed.

Usage:

```text
calkit dvc [OPTIONS]
```

<a id="top-command-jupyter"></a>

### `calkit jupyter`

Run a command with the Jupyter CLI.

Usage:

```text
calkit jupyter [OPTIONS]
```

<a id="top-command-map-paths"></a>

### `calkit map-paths`

Map paths in a project.

Currently this is done with copying. Outputs are ensured to be ignored by Git.

Usage:

```text
calkit map-paths [OPTIONS]
```

Options:

| Option                 | Type      | Required | Default | Description                                                                                                                                                   |
| ---------------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--file-to-file`       | list[str] | no       |         | Map a file to another file, e.g., --file-to-file 'results.tex->paper/results.tex'.                                                                            |
| `--file-to-dir`        | list[str] | no       |         | Map a file into a directory, e.g., --file-to-dir 'results.tex->paper/results'.                                                                                |
| `--dir-to-dir-replace` | list[str] | no       |         | Copy directory to another directory and replace it, e.g., --dir-to-dir-replace 'figures->paper/figures'.                                                      |
| `--dir-to-dir-merge`   | list[str] | no       |         | Merge directory into another directory. This is useful for merging contents of one directory into another, e.g., --dir-to-dir-merge 'figures->paper/figures'. |

<a id="top-command-xr"></a>

### `calkit xr`

Execute a command and if successful, record in the pipeline.

Usage:

```text
calkit xr [OPTIONS] CMD...
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                                                                                                                                          |
| -------- | --------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `cmd`    | list[str] | yes      |         | Command to execute and record. If the first argument is a script, notebook, or document, it will be treated as a stage with that file as the target. Any command, including arguments, is supported. |

Options:

| Option                | Type      | Required | Default | Description                                                                                                                                                                                                                                                                                                     |
| --------------------- | --------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--environment`, `-e` | str       | no       |         | Name of or path the spec file for the environment to use.                                                                                                                                                                                                                                                       |
| `--input`, `-i`       | list[str] | no       |         | Input paths to record.                                                                                                                                                                                                                                                                                          |
| `--output`, `-o`      | list[str] | no       |         | Output paths to record.                                                                                                                                                                                                                                                                                         |
| `--no-detect-io`      | boolean   | no       | False   | Don't attempt to detect inputs and outputs from the command, script, or notebook.                                                                                                                                                                                                                               |
| `--stage`             | str       | no       |         | Name of the DVC stage to create for this command. If not provided, a name will be generated automatically.                                                                                                                                                                                                      |
| `--dry-run`, `-d`     | boolean   | no       | False   | Print the environment and stage that would be created without modifying calkit.yaml or executing the command.                                                                                                                                                                                                   |
| `--no-record`         | boolean   | no       | False   | Execute without recording: run as usual, then restore calkit.yaml, dvc.yaml and .dvc and remove derived files, keeping only what the run produced (annotations, injected output, stage outputs) and the run log. Useful for checking that a Markdown file is runnable in a project that isn't a Calkit project. |
| `--json`              | boolean   | no       | False   | Print xr results as JSON.                                                                                                                                                                                                                                                                                       |
| `--force`, `-f`       | boolean   | no       | False   | Force running stage even if it's up-to-date.                                                                                                                                                                                                                                                                    |
| `--verbose`, `-v`     | boolean   | no       | False   | Print verbose output.                                                                                                                                                                                                                                                                                           |

## Command groups

<a id="command-group-config"></a>

### `calkit config`

Configure Calkit.

| Command                                                   | Description                                                                            |
| --------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| [`set`](#subcommand-config-set)                           | Set a value in the config.                                                             |
| [`get`](#subcommand-config-get)                           | Get and print a value from the config.                                                 |
| [`unset`](#subcommand-config-unset)                       | Unset a value in the config, returning it to default.                                  |
| [`remote`](#subcommand-config-remote)                     | Set up the Calkit hub as the default DVC remote and store a token in the local config. |
| [`remote-auth`](#subcommand-config-remote-auth)           | Store a Calkit hub token in the local DVC config for all Calkit remotes.               |
| [`list`](#subcommand-config-list)                         | List keys in the config.                                                               |
| [`github-ssh`](#subcommand-config-github-ssh)             | Walk through the process of adding an SSH key to GitHub.                               |
| [`github-codespace`](#subcommand-config-github-codespace) | Configure a GitHub Codespace.                                                          |

<a id="subcommand-config-set"></a>

#### `calkit config set`

Set a value in the config.

Usage:

```text
calkit config set KEY VALUE
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `key`    | str  | yes      |         |             |
| `value`  | str  | yes      |         |             |

<a id="subcommand-config-get"></a>

#### `calkit config get`

Get and print a value from the config.

Usage:

```text
calkit config get KEY
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `key`    | str  | yes      |         |             |

<a id="subcommand-config-unset"></a>

#### `calkit config unset`

Unset a value in the config, returning it to default.

Usage:

```text
calkit config unset KEY
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `key`    | str  | yes      |         |             |

<a id="subcommand-config-remote"></a>

#### `calkit config remote`

Set up the Calkit hub as the default DVC remote and store a token in the local config.

Deprecated: this configures the project, not Calkit itself, which is what the rest of this app is for.

Usage:

```text
calkit config remote [OPTIONS]
```

Options:

| Option        | Type    | Required | Default | Description                                                         |
| ------------- | ------- | -------- | ------- | ------------------------------------------------------------------- |
| `--http`      | boolean | no       | False   | Use the legacy HTTP URL for the Calkit DVC remote instead of ck://. |
| `--no-commit` | boolean | no       | False   | Do not commit changes to DVC config.                                |

<a id="subcommand-config-remote-auth"></a>

#### `calkit config remote-auth`

Store a Calkit hub token in the local DVC config for all Calkit remotes.

Usage:

```text
calkit config remote-auth
```

<a id="subcommand-config-list"></a>

#### `calkit config list`

List keys in the config.

Usage:

```text
calkit config list
```

<a id="subcommand-config-github-ssh"></a>

#### `calkit config github-ssh`

Walk through the process of adding an SSH key to GitHub.

Usage:

```text
calkit config github-ssh
```

<a id="subcommand-config-github-codespace"></a>

#### `calkit config github-codespace`

Configure a GitHub Codespace.

Typically this will simply mean we exchange a GitHub token for a Calkit token to use for pushing with DVC.

If this is run outside a Codespace, typically nothing will happen.

Usage:

```text
calkit config github-codespace
```

<a id="command-group-new-create"></a>

### `calkit new|create`

Create a new Calkit object.

| Command                                                                   | Description                                                                                                                                                  |
| ------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| [`project`](#subcommand-new-create-project)                               | Create a new project.                                                                                                                                        |
| [`figure\|fig`](#subcommand-new-create-figure-fig)                        | Create a new figure.                                                                                                                                         |
| [`result`](#subcommand-new-create-result)                                 | Declare a new result.                                                                                                                                        |
| [`presentation\|pres`](#subcommand-new-create-presentation-pres)          | Declare a new presentation, or, with a template, create one.                                                                                                 |
| [`document\|doc`](#subcommand-new-create-document-doc)                    | Create a new document and a stage that builds it.                                                                                                            |
| [`google-slides`](#subcommand-new-create-google-slides)                   | Create a Google Slides presentation and add it to the project, with a stage that exports it.                                                                 |
| [`google-docs-sync`](#subcommand-new-create-google-docs-sync)             | Keep a Markdown file the same as a Google Docs document, so it can be edited in either place.                                                                |
| [`question`](#subcommand-new-create-question)                             | Add a new question.                                                                                                                                          |
| [`subproject`](#subcommand-new-create-subproject)                         | Create a subproject in a folder of this project.                                                                                                             |
| [`ref-value`](#subcommand-new-create-ref-value)                           | Record a value a document quotes from a reference, to cite with \ckrefval.                                                                                   |
| [`comment`](#subcommand-new-create-comment)                               | Start a review comment thread above a paragraph of a LaTeX, Typst, or Markdown document, or after the text it's about in a Quarto document, printing its ID. |
| [`notebook\|nb`](#subcommand-new-create-notebook-nb)                      | Add a new notebook.                                                                                                                                          |
| [`docker-env`](#subcommand-new-create-docker-env)                         | Create a new Docker environment.                                                                                                                             |
| [`foreach-stage`](#subcommand-new-create-foreach-stage)                   | Create a new DVC 'foreach' stage.                                                                                                                            |
| [`dataset`](#subcommand-new-create-dataset)                               | Create a new dataset.                                                                                                                                        |
| [`publication\|pub`](#subcommand-new-create-publication-pub)              | Create a new publication.                                                                                                                                    |
| [`conda-env`](#subcommand-new-create-conda-env)                           | Create a new Conda environment.                                                                                                                              |
| [`uv-env`](#subcommand-new-create-uv-env)                                 | Create a new uv project environment.                                                                                                                         |
| [`npm-env`](#subcommand-new-create-npm-env)                               | Create a new npm environment for JavaScript packages.                                                                                                        |
| [`bun-env`](#subcommand-new-create-bun-env)                               | Create a new Bun environment for JavaScript packages, run with Bun rather than Node.                                                                         |
| [`slurm-env`](#subcommand-new-create-slurm-env)                           | Create a new SLURM environment.                                                                                                                              |
| [`pbs-env`](#subcommand-new-create-pbs-env)                               | Create a new PBS environment.                                                                                                                                |
| [`uv-venv`](#subcommand-new-create-uv-venv)                               | Create a new uv virtual environment.                                                                                                                         |
| [`venv`](#subcommand-new-create-venv)                                     | Create a new Python virtual environment with venv.                                                                                                           |
| [`pixi-env`](#subcommand-new-create-pixi-env)                             | Create a new pixi virtual environment.                                                                                                                       |
| [`julia-env`](#subcommand-new-create-julia-env)                           | Create a new Julia environment or add an existing one to calkit.yaml.                                                                                        |
| [`renv`](#subcommand-new-create-renv)                                     | Create a new R environment with renv.                                                                                                                        |
| [`texlive-env`](#subcommand-new-create-texlive-env)                       | Create a new TeX Live environment, which builds LaTeX documents without Docker or a system TeX.                                                              |
| [`matlab-env`](#subcommand-new-create-matlab-env)                         | Create a new MATLAB environment, with a locked MATLAB release, products, project paths, and packages.                                                        |
| [`octave-env`](#subcommand-new-create-octave-env)                         | Create a new Octave environment, with a locked Octave version, project paths, and packages from Octave's package index.                                      |
| [`nix-env`](#subcommand-new-create-nix-env)                               | Create a new Nix flake-based environment.                                                                                                                    |
| [`status`](#subcommand-new-create-status)                                 | Add a new project status to the log.                                                                                                                         |
| [`python-script-stage`](#subcommand-new-create-python-script-stage)       | Add a stage to the pipeline that runs a Python script.                                                                                                       |
| [`julia-script-stage`](#subcommand-new-create-julia-script-stage)         | Add a stage to the pipeline that runs a Julia script.                                                                                                        |
| [`matlab-script-stage`](#subcommand-new-create-matlab-script-stage)       | Add a stage to the pipeline that runs a MATLAB script.                                                                                                       |
| [`latex-stage`](#subcommand-new-create-latex-stage)                       | Add a stage to the pipeline that compiles a LaTeX document.                                                                                                  |
| [`markdown-stage`](#subcommand-new-create-markdown-stage)                 | Add a stage to the pipeline from a Markdown file: its annotated code blocks, and optionally a PDF of it.                                                     |
| [`typst-stage`](#subcommand-new-create-typst-stage)                       | Add a stage to the pipeline that compiles a Typst document.                                                                                                  |
| [`quarto-stage`](#subcommand-new-create-quarto-stage)                     | Add a stage to the pipeline that renders a Quarto document.                                                                                                  |
| [`myst-stage`](#subcommand-new-create-myst-stage)                         | Add a stage to the pipeline that builds a MyST project, or one document in it.                                                                               |
| [`mermaid-stage`](#subcommand-new-create-mermaid-stage)                   | Add a stage to the pipeline that draws a Mermaid diagram.                                                                                                    |
| [`jupyter-notebook-stage`](#subcommand-new-create-jupyter-notebook-stage) | Add a stage to the pipeline that runs a Jupyter notebook.                                                                                                    |
| [`release`](#subcommand-new-create-release)                               | Create a new release.                                                                                                                                        |
| [`workspace`](#subcommand-new-create-workspace)                           | Create another workspace for this project, e.g., to work on a change without disturbing this one.                                                            |
| [`kit`](#subcommand-new-create-kit)                                       | Write a copy of a figure or document with a kit embedded.                                                                                                    |

<a id="subcommand-new-create-project"></a>

#### `calkit new|create project`

Create a new project.

Usage:

```text
calkit new|create project [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description                  |
| -------- | ---- | -------- | ------- | ---------------------------- |
| `path`   | str  | yes      |         | Where to create the project. |

Options:

| Option                       | Type    | Required | Default | Description                                                                                                                                                                                                 |
| ---------------------------- | ------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`               | str     | no       |         | Project name. Will be inferred as kebab-cased directory name if not provided.                                                                                                                               |
| `--title`                    | str     | no       |         | Project title.                                                                                                                                                                                              |
| `--description`              | str     | no       |         | Project description.                                                                                                                                                                                        |
| `--hub`, `--cloud`           | str     | no       |         | Create this project on a Calkit hub (and GitHub). Optionally takes a hub URL; bare --hub (or the special value 'default') uses the default_hub config value, else calkit.io. --cloud is a deprecated alias. |
| `--public`                   | boolean | no       | False   | Create as a public project if --hub is selected.                                                                                                                                                            |
| `--git-url`                  | str     | no       |         | Git repo URL. Usually https://github.com/{your_name}/{project_name}.                                                                                                                                        |
| `--template`, `--from`, `-t` | str     | no       |         | Template from which to derive the project: a hub project as 'owner/project' or its hub URL, or a Git URL on any host, e.g., 'https://github.com/owner/repo/dir'.                                            |
| `--no-commit`                | boolean | no       |         | Do not commit changes to Git.                                                                                                                                                                               |
| `--overwrite`, `-f`          | boolean | no       | False   | Overwrite project if one already exists.                                                                                                                                                                    |
| `--verbose`                  | boolean | no       | False   | Print verbose output.                                                                                                                                                                                       |

<a id="subcommand-new-create-figure-fig"></a>

#### `calkit new|create figure|fig`

Create a new figure.

Usage:

```text
calkit new|create figure|fig [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `path`   | str  | yes      |         |             |

Options:

| Option                   | Type      | Required | Default | Description                                                                                             |
| ------------------------ | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------- |
| `--title`                | str       | yes      |         |                                                                                                         |
| `--description`          | str       | no       |         |                                                                                                         |
| `--stage`                | str       | no       |         | Name of the pipeline stage that generates this figure.                                                  |
| `--cmd`                  | str       | no       |         | Command to add to the stage, if specified.                                                              |
| `--dep`                  | list[str] | no       |         | Path to stage dependency.                                                                               |
| `--out`                  | list[str] | no       |         | Path to stage output. Figure path will be added automatically.                                          |
| `--deps-from-stage-outs` | str       | no       |         | Stage name from which to add outputs as dependencies.                                                   |
| `--created-by-email`     | str       | no       |         | Email of whoever made this figure, for one drawn by hand rather than produced by a stage.               |
| `--created-by-name`      | str       | no       |         | Their name.                                                                                             |
| `--created-by-orcid`     | str       | no       |         | ORCID of whoever made this figure.                                                                      |
| `--created-with-ai`      | list[str] | no       |         | Generative AI tool they used, e.g. 'Claude Opus 5'. Repeat for several.                                 |
| `--google-slide`         | str       | no       |         | URL of a Google Slides slide to export the figure from, cropped to what's drawn on it, e.g., a diagram. |
| `--no-commit`            | boolean   | no       | False   |                                                                                                         |
| `--overwrite`, `-f`      | boolean   | no       | False   | Overwrite existing figure if one exists.                                                                |

<a id="subcommand-new-create-result"></a>

#### `calkit new|create result`

Declare a new result.

Usage:

```text
calkit new|create result [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `path`   | str  | yes      |         |             |

Options:

| Option              | Type    | Required | Default | Description                                                                                    |
| ------------------- | ------- | -------- | ------- | ---------------------------------------------------------------------------------------------- |
| `--name`            | str     | no       |         | Short handle for referring to this result, which stays stable if the file is renamed.          |
| `--title`           | str     | no       |         |                                                                                                |
| `--key`             | str     | no       |         | Path to the value within the file, e.g., 'metrics.mean'. Omit if the whole file is the result. |
| `--description`     | str     | no       |         |                                                                                                |
| `--stage`           | str     | no       |         | Name of the pipeline stage that generates this result.                                         |
| `--no-commit`       | boolean | no       | False   |                                                                                                |
| `--overwrite`, `-f` | boolean | no       | False   | Overwrite existing result if one exists.                                                       |

<a id="subcommand-new-create-presentation-pres"></a>

#### `calkit new|create presentation|pres`

Declare a new presentation, or, with a template, create one.

Usage:

```text
calkit new|create presentation|pres [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description                                                                 |
| -------- | ---- | -------- | ------- | --------------------------------------------------------------------------- |
| `path`   | str  | yes      |         | Path for the presentation. With a template, its source, or a folder for it. |

Options:

| Option                | Type    | Required | Default | Description                                                                                                          |
| --------------------- | ------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------- |
| `--title`             | str     | yes      |         |                                                                                                                      |
| `--description`       | str     | no       |         |                                                                                                                      |
| `--kind`              | str     | no       |         | Kind of presentation, either 'slides' or 'poster'.                                                                   |
| `--stage`             | str     | no       |         | Name of the pipeline stage that generates this presentation.                                                         |
| `--template`, `-t`    | str     | no       |         | Template to start its source from, e.g., 'latex/beamer', with a stage that builds it, as 'calkit new document' does. |
| `--environment`, `-e` | str     | no       |         | Environment for its stage, when creating it.                                                                         |
| `--myst`              | boolean | no       | False   | Start a .md source as MyST (front matter) rather than plain Markdown.                                                |
| `--no-commit`         | boolean | no       | False   |                                                                                                                      |
| `--overwrite`, `-f`   | boolean | no       | False   | Overwrite existing presentation if one exists.                                                                       |

<a id="subcommand-new-create-document-doc"></a>

#### `calkit new|create document|doc`

Create a new document and a stage that builds it.

For a publication or presentation, use 'calkit new publication' or 'calkit new presentation' with its source as the path.

Usage:

```text
calkit new|create document|doc [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description                                                                                                                 |
| -------- | ---- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------- |
| `path`   | str  | yes      |         | Path for the document. Its extension sets the format: .tex (LaTeX), .qmd (Quarto), .typ (Typst), or .md (Markdown or MyST). |

Options:

| Option                | Type    | Required | Default | Description                                                                                                                                                                          |
| --------------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `--title`             | str     | yes      |         | Title of the document.                                                                                                                                                               |
| `--description`       | str     | no       |         | Description of the document.                                                                                                                                                         |
| `--myst`              | boolean | no       | False   | Start a .md document as MyST (front matter) rather than plain Markdown.                                                                                                              |
| `--template`, `-t`    | str     | no       |         | Template to start from, of the document's format, e.g., 'latex/article' or 'typst/arxiv'.                                                                                            |
| `--stage`             | str     | no       |         | Name of the pipeline stage to add that builds it, e.g., 'paper'; its folder's name, or with none, its own, by default.                                                               |
| `--no-stage`          | boolean | no       | False   | Don't add a stage that builds it.                                                                                                                                                    |
| `--environment`, `-e` | str     | no       |         | Environment for its stage, which should provide its format's tool; for LaTeX, the project's TeX Live environment or a new one, and otherwise this machine's (`_system`), by default. |
| `--no-commit`         | boolean | no       | False   | Do not commit resulting changes to the repo.                                                                                                                                         |
| `--overwrite`, `-f`   | boolean | no       | False   | Overwrite the file if it exists.                                                                                                                                                     |

<a id="subcommand-new-create-google-slides"></a>

#### `calkit new|create google-slides`

Create a Google Slides presentation and add it to the project, with a stage that exports it.

Usage:

```text
calkit new|create google-slides [OPTIONS]
```

Options:

| Option        | Type      | Required | Default | Description                                                                  |
| ------------- | --------- | -------- | ------- | ---------------------------------------------------------------------------- |
| `--title`     | str       | yes      |         | Its title.                                                                   |
| `--path`      | str       | yes      |         | PDF to export it to, e.g., 'poster/poster.pdf'.                              |
| `--kind`      | str       | no       |         | Kind of presentation, either 'slides' or 'poster'.                           |
| `--stage`     | str       | no       |         | Name of the stage that exports it. Defaults to 'export-' and the PDF's name. |
| `--figure`    | list[str] | no       |         | Project figure to put in it, a PNG, JPEG, or GIF.                            |
| `--no-pptx`   | boolean   | no       | False   | Don't keep a PowerPoint copy in the project.                                 |
| `--no-commit` | boolean   | no       | False   |                                                                              |

<a id="subcommand-new-create-google-docs-sync"></a>

#### `calkit new|create google-docs-sync`

Keep a Markdown file the same as a Google Docs document, so it can be edited in either place.

The file is written from the document, and 'calkit sync' then brings edits in from Google Docs and sends the project's. To only bring them in, use 'calkit import google-docs'.

Usage:

```text
calkit new|create google-docs-sync [OPTIONS] URL PATH
```

Arguments:

| Argument | Type | Required | Default | Description                                                    |
| -------- | ---- | -------- | ------- | -------------------------------------------------------------- |
| `url`    | str  | yes      |         | The document's URL.                                            |
| `path`   | str  | yes      |         | Markdown file to keep the same as it, e.g., 'docs/methods.md'. |

Options:

| Option          | Type    | Required | Default | Description                                        |
| --------------- | ------- | -------- | ------- | -------------------------------------------------- |
| `--no-comments` | boolean | no       | False   | Leave its comments out of the file.                |
| `--overwrite`   | boolean | no       | False   | Replace a file that's different from the document. |
| `--no-commit`   | boolean | no       | False   |                                                    |

<a id="subcommand-new-create-question"></a>

#### `calkit new|create question`

Add a new question.

Usage:

```text
calkit new|create question [OPTIONS] QUESTION
```

Arguments:

| Argument   | Type | Required | Default | Description |
| ---------- | ---- | -------- | ------- | ----------- |
| `question` | str  | yes      |         |             |

Options:

| Option     | Type    | Required | Default | Description |
| ---------- | ------- | -------- | ------- | ----------- |
| `--commit` | boolean | no       | False   |             |

<a id="subcommand-new-create-subproject"></a>

#### `calkit new|create subproject`

Create a subproject in a folder of this project.

A subproject's pipeline runs and is checked with this project's, and it shares this project's Git repo and DVC storage. A folder that already holds a project is made a subproject, keeping its calkit.yaml.

Usage:

```text
calkit new|create subproject [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description                                 |
| -------- | ---- | -------- | ------- | ------------------------------------------- |
| `path`   | str  | yes      |         | Folder for the subproject, in this project. |

Options:

| Option                | Type    | Required | Default | Description                                             |
| --------------------- | ------- | -------- | ------- | ------------------------------------------------------- |
| `--name`, `-n`        | str     | no       |         | Name, unique in this project; defaults to the folder's. |
| `--title`, `-t`       | str     | no       |         | Title; defaults to the folder's name.                   |
| `--description`, `-d` | str     | no       |         | Description.                                            |
| `--no-commit`         | boolean | no       | False   | Do not commit the changes.                              |

<a id="subcommand-new-create-ref-value"></a>

#### `calkit new|create ref-value`

Record a value a document quotes from a reference, to cite with \ckrefval.

It's checked against the reference's PDF, if one can be found, unless --no-check is given.

Usage:

```text
calkit new|create ref-value [OPTIONS] KEY NAME
```

Arguments:

| Argument | Type | Required | Default | Description                                        |
| -------- | ---- | -------- | ------- | -------------------------------------------------- |
| `key`    | str  | yes      |         | Citation key of the reference.                     |
| `name`   | str  | yes      |         | A name for the value, unique within the reference. |

Options:

| Option                | Type    | Required | Default | Description                                                                     |
| --------------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------- |
| `--value`             | str     | yes      |         | The value, as the reference gives it.                                           |
| `--page`              | int     | no       |         | The page of the reference's PDF, counting from 1.                               |
| `--context`           | str     | no       |         | The passage the value is used in, copied from the reference.                    |
| `--description`, `-d` | str     | no       |         | What the value is.                                                              |
| `--collection`        | str     | no       |         | The reference collection, e.g., references.bib, if the key is in more than one. |
| `--no-check`          | boolean | no       | False   | Don't check it against the reference's PDF.                                     |

<a id="subcommand-new-create-comment"></a>

#### `calkit new|create comment`

Start a review comment thread above a paragraph of a LaTeX, Typst, or Markdown document, or after the text it's about in a Quarto document, printing its ID.

A comment on a PDF is added to the publication's review file instead, as a numbered item saying where it's about, e.g., Page 3, line 120 ("quoted text"), in a section like Major comments, so it can be pasted into a journal's review form. The review file is listed in calkit.yaml and made beside the PDF if there isn't one.

Usage:

```text
calkit new|create comment [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description                                                         |
| -------- | ---- | -------- | ------- | ------------------------------------------------------------------- |
| `path`   | str  | yes      |         | File to comment in, or a PDF, whose comments go in its review file. |

Options:

| Option         | Type    | Required | Default | Description                                                                                                            |
| -------------- | ------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------- |
| `--text`, `-m` | str     | yes      |         | The comment.                                                                                                           |
| `--line`, `-l` | int     | no       |         | A line in, or just above, the paragraph to comment on; for a PDF, the line number printed in its margin, if any.       |
| `--page`       | int     | no       |         | For a PDF, the page it's about.                                                                                        |
| `--highlight`  | str     | no       |         | Rendered text in the paragraph it's about.                                                                             |
| `--section`    | str     | no       |         | For a PDF, the review's comments section to add it to (e.g., major or minor), made if missing; defaults to the last.   |
| `--occ`        | int     | no       | 0       | Which occurrence of the highlight text, from 0.                                                                        |
| `--column`     | int     | no       |         | Where the highlight starts on --line, from 0, to set --occ from; it's dropped where it can't go, e.g., in Quarto code. |
| `--author`     | str     | no       |         | Defaults to Git's user.name.                                                                                           |
| `--email`      | str     | no       |         | Defaults to Git's user.email.                                                                                          |
| `--json`       | boolean | no       | False   | Output the thread as JSON.                                                                                             |

<a id="subcommand-new-create-notebook-nb"></a>

#### `calkit new|create notebook|nb`

Add a new notebook.

Usage:

```text
calkit new|create notebook|nb [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description              |
| -------- | ---- | -------- | ------- | ------------------------ |
| `path`   | str  | yes      |         | Notebook path (relative) |

Options:

| Option          | Type    | Required | Default | Description                                         |
| --------------- | ------- | -------- | ------- | --------------------------------------------------- |
| `--title`       | str     | yes      |         |                                                     |
| `--description` | str     | no       |         |                                                     |
| `--stage`       | str     | no       |         | Name of the pipeline stage that runs this notebook. |
| `--commit`      | boolean | no       | False   |                                                     |

<a id="subcommand-new-create-docker-env"></a>

#### `calkit new|create docker-env`

Create a new Docker environment.

Usage:

```text
calkit new|create docker-env [OPTIONS]
```

Options:

| Option              | Type      | Required | Default | Description                                                                                                                                                                                            |
| ------------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `--name`, `-n`      | str       | yes      |         | Environment name.                                                                                                                                                                                      |
| `--image`           | str       | no       |         | Image identifier. Should be unique and descriptive. Will default to environment name if not specified.                                                                                                 |
| `--from`            | str       | no       |         | Base image, e.g., 'ubuntu', if creating a Dockerfile.                                                                                                                                                  |
| `--path`            | str       | no       |         | Dockerfile path. Will default to 'Dockerfile' if --from is specified.                                                                                                                                  |
| `--add-layer`       | list[str] | no       |         | Add a layer (options: miniforge, foampy, uv, julia).                                                                                                                                                   |
| `--env-var`         | list[str] | no       |         | Environment variables to set in the container.                                                                                                                                                         |
| `--gpus`            | str       | no       |         |                                                                                                                                                                                                        |
| `--arg`             | list[str] | no       |         | Arguments to use when running container.                                                                                                                                                               |
| `--input`, `--dep`  | list[str] | no       |         | Path to a file that gets added to the container, so editing it rebuilds the image.                                                                                                                     |
| `--wdir`            | str       | no       | /work   | Working directory.                                                                                                                                                                                     |
| `--command-mode`    | str       | no       | shell   | How to execute commands in the container: 'shell' runs shell -c, 'entrypoint' passes args directly to the image entrypoint.                                                                            |
| `--user`            | str       | no       |         | User account to use to run the container.                                                                                                                                                              |
| `--platform`        | str       | no       |         | Platform to pull and run the image as, e.g., 'linux/amd64'.                                                                                                                                            |
| `--registry`        | str       | no       |         | Registry prefix to push built images to and pull them from instead of rebuilding, e.g., 'ghcr.io/someone/some-project', or 'ghcr.io' for the project's own namespace in the GitHub Container Registry. |
| `--platform-build`  | list[str] | no       |         | Platform to build the image for, as opposed to --platform, which is the one it's pulled and run as. Repeat for a multi-platform image, which requires a registry.                                      |
| `--port`            | list[str] | no       |         | Ports to expose in the container, e.g., '8080:80'. Can be specified multiple times.                                                                                                                    |
| `--description`     | str       | no       |         | Description.                                                                                                                                                                                           |
| `--overwrite`, `-f` | boolean   | no       | False   | Overwrite any existing environment with this name.                                                                                                                                                     |
| `--no-commit`       | boolean   | no       | False   | Do not commit changes.                                                                                                                                                                                 |
| `--no-check`        | boolean   | no       | False   | Do not check environment is up-to-date after creation.                                                                                                                                                 |

<a id="subcommand-new-create-foreach-stage"></a>

#### `calkit new|create foreach-stage`

Create a new DVC 'foreach' stage.

The list of values must be a simple list. For more complex objects, edit dvc.yaml directly.

Usage:

```text
calkit new|create foreach-stage [OPTIONS] VALS...
```

Arguments:

| Argument | Type      | Required | Default | Description            |
| -------- | --------- | -------- | ------- | ---------------------- |
| `vals`   | list[str] | yes      |         | Values to iterate over |

Options:

| Option              | Type      | Required | Default | Description                                              |
| ------------------- | --------- | -------- | ------- | -------------------------------------------------------- |
| `--cmd`             | str       | yes      |         | Command to run. Can include {var} to fill with variable. |
| `--name`, `-n`      | str       | yes      |         | Stage name.                                              |
| `--dep`             | list[str] | no       |         | Path to add as a dependency.                             |
| `--out`             | list[str] | no       |         | Path to add as an output.                                |
| `--overwrite`, `-f` | boolean   | no       | False   | Overwrite stage if one already exists.                   |
| `--no-commit`       | boolean   | no       | False   | Do not commit changes.                                   |

<a id="subcommand-new-create-dataset"></a>

#### `calkit new|create dataset`

Create a new dataset.

Usage:

```text
calkit new|create dataset [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `path`   | str  | yes      |         |             |

Options:

| Option                   | Type      | Required | Default | Description                                                                                                       |
| ------------------------ | --------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------- |
| `--title`                | str       | yes      |         |                                                                                                                   |
| `--description`          | str       | yes      |         |                                                                                                                   |
| `--stage`                | str       | no       |         | Name of the pipeline stage that generates this dataset.                                                           |
| `--cmd`                  | str       | no       |         | Command to add to the stage, if specified.                                                                        |
| `--dep`                  | list[str] | no       |         | Path to stage dependency.                                                                                         |
| `--out`                  | list[str] | no       |         | Path to stage output. Dataset path will be added automatically.                                                   |
| `--deps-from-stage-outs` | str       | no       |         | Stage name from which to add outputs as dependencies.                                                             |
| `--created-by-email`     | str       | no       |         | Email of whoever collected this data for the project, which marks it as primary rather than imported or computed. |
| `--created-by-name`      | str       | no       |         | Their name.                                                                                                       |
| `--created-by-orcid`     | str       | no       |         | ORCID of whoever collected this data.                                                                             |
| `--created-with-ai`      | list[str] | no       |         | Generative AI tool they used, e.g. 'Claude Opus 5'. Repeat for several.                                           |
| `--no-commit`            | boolean   | no       | False   |                                                                                                                   |
| `--overwrite`, `-f`      | boolean   | no       | False   | Overwrite existing dataset if one exists.                                                                         |

<a id="subcommand-new-create-publication-pub"></a>

#### `calkit new|create publication|pub`

Create a new publication.

Usage:

```text
calkit new|create publication|pub [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description                                                                                                                                                              |
| -------- | ---- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `path`   | str  | yes      |         | Path for the publication: its source, e.g., paper/main.tex, to create it, with a stage that builds it, or its output, e.g., a PDF, or, with a template, a folder for it. |

Options:

| Option                   | Type      | Required | Default | Description                                                                            |
| ------------------------ | --------- | -------- | ------- | -------------------------------------------------------------------------------------- |
| `--title`                | str       | yes      |         | The title of the publication.                                                          |
| `--kind`                 | str       | yes      |         | Kind of the publication, e.g., 'journal-article'.                                      |
| `--description`          | str       | no       |         | A description of the publication.                                                      |
| `--stage`                | str       | no       |         | Name of the pipeline stage to build the output file.                                   |
| `--dep`                  | list[str] | no       |         | Path to stage dependency.                                                              |
| `--deps-from-stage-outs` | str       | no       |         | Stage name from which to add outputs as dependencies.                                  |
| `--template`, `-t`       | str       | no       |         | Template with which to create the source files. Should be in the format {type}/{name}. |
| `--environment`          | str       | no       |         | Name of the build environment to create, if desired.                                   |
| `--myst`                 | boolean   | no       | False   | Start a .md source as MyST (front matter) rather than plain Markdown.                  |
| `--no-commit`            | boolean   | no       | False   | Do not commit resulting changes to the repo.                                           |
| `--overwrite`, `-f`      | boolean   | no       | False   | Overwrite existing objects if they already exist.                                      |

<a id="subcommand-new-create-conda-env"></a>

#### `calkit new|create conda-env`

Create a new Conda environment.

Usage:

```text
calkit new|create conda-env [OPTIONS] [PACKAGES...]
```

Arguments:

| Argument   | Type      | Required | Default | Description                             |
| ---------- | --------- | -------- | ------- | --------------------------------------- |
| `packages` | list[str] | no       |         | Packages to include in the environment. |

Options:

| Option              | Type      | Required | Default         | Description                                                                                                                                                                                     |
| ------------------- | --------- | -------- | --------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`      | str       | yes      |                 | Environment name.                                                                                                                                                                               |
| `--conda-name`      | str       | no       |                 | Name to use in the Conda environment file, if desired. Will be automatically generated if not provided. Note that these should be unique since Conda environments are a system-wide collection. |
| `--path`            | str       | no       | environment.yml | Environment YAML file path.                                                                                                                                                                     |
| `--pip`             | list[str] | no       |                 | Packages to install with pip.                                                                                                                                                                   |
| `--prefix`          | str       | no       |                 | Prefix for environment location.                                                                                                                                                                |
| `--description`     | str       | no       |                 | Description.                                                                                                                                                                                    |
| `--overwrite`, `-f` | boolean   | no       | False           | Overwrite any existing environment with this name.                                                                                                                                              |
| `--no-commit`       | boolean   | no       | False           | Do not commit changes.                                                                                                                                                                          |
| `--no-check`        | boolean   | no       | False           | Do not check environment is up-to-date after creation.                                                                                                                                          |

<a id="subcommand-new-create-uv-env"></a>

#### `calkit new|create uv-env`

Create a new uv project environment.

Usage:

```text
calkit new|create uv-env [OPTIONS] [PACKAGES...]
```

Arguments:

| Argument   | Type      | Required | Default | Description                                                                      |
| ---------- | --------- | -------- | ------- | -------------------------------------------------------------------------------- |
| `packages` | list[str] | no       |         | Packages to include in the environment, e.g., 'pandas==2.2.3' to keep a version. |

Options:

| Option           | Type    | Required | Default | Description                                            |
| ---------------- | ------- | -------- | ------- | ------------------------------------------------------ |
| `--name`, `-n`   | str     | no       | main    | Environment name.                                      |
| `--path`         | str     | no       |         | Environment file path. Must end with 'pyproject.toml'. |
| `--python`, `-p` | str     | no       |         | Python version.                                        |
| `--description`  | str     | no       |         | Description.                                           |
| `--no-check`     | boolean | no       | False   | Do not check environment is up-to-date after creation. |
| `--no-commit`    | boolean | no       | False   | Do not commit changes.                                 |

<a id="subcommand-new-create-npm-env"></a>

#### `calkit new|create npm-env`

Create a new npm environment for JavaScript packages.

Usage:

```text
calkit new|create npm-env [OPTIONS] [PACKAGES...]
```

Arguments:

| Argument   | Type      | Required | Default | Description                                                                                              |
| ---------- | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------- |
| `packages` | list[str] | no       |         | Packages to include in the environment, e.g., '@mermaid-js/mermaid-cli' or 'd3@7.9.0' to keep a version. |

Options:

| Option          | Type    | Required | Default | Description                                            |
| --------------- | ------- | -------- | ------- | ------------------------------------------------------ |
| `--name`, `-n`  | str     | yes      |         | Environment name.                                      |
| `--path`        | str     | no       |         | Environment file path. Must end with 'package.json'.   |
| `--description` | str     | no       |         | Description.                                           |
| `--no-check`    | boolean | no       | False   | Do not check environment is up-to-date after creation. |
| `--no-commit`   | boolean | no       | False   | Do not commit changes.                                 |

<a id="subcommand-new-create-bun-env"></a>

#### `calkit new|create bun-env`

Create a new Bun environment for JavaScript packages, run with Bun rather than Node.

Usage:

```text
calkit new|create bun-env [OPTIONS] [PACKAGES...]
```

Arguments:

| Argument   | Type      | Required | Default | Description                                                                                              |
| ---------- | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------- |
| `packages` | list[str] | no       |         | Packages to include in the environment, e.g., '@mermaid-js/mermaid-cli' or 'd3@7.9.0' to keep a version. |

Options:

| Option          | Type    | Required | Default | Description                                            |
| --------------- | ------- | -------- | ------- | ------------------------------------------------------ |
| `--name`, `-n`  | str     | yes      |         | Environment name.                                      |
| `--path`        | str     | no       |         | Environment file path. Must end with 'package.json'.   |
| `--description` | str     | no       |         | Description.                                           |
| `--no-check`    | boolean | no       | False   | Do not check environment is up-to-date after creation. |
| `--no-commit`   | boolean | no       | False   | Do not commit changes.                                 |

<a id="subcommand-new-create-slurm-env"></a>

#### `calkit new|create slurm-env`

Create a new SLURM environment.

Usage:

```text
calkit new|create slurm-env [OPTIONS]
```

Options:

| Option                  | Type      | Required | Default   | Description                                                                                                                                                                                                             |
| ----------------------- | --------- | -------- | --------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`          | str       | yes      |           | Environment name.                                                                                                                                                                                                       |
| `--host`                | str       | no       | localhost | Host where SLURM commands should run.                                                                                                                                                                                   |
| `--default-option`      | list[str] | no       |           | Default sbatch/srun option string (for example --gpus=1). Repeat for multiple options.                                                                                                                                  |
| `--default-setup`       | list[str] | no       |           | Default shell setup command to run before SLURM jobs (for example 'module load julia/1.11'). Repeat for multiple commands.                                                                                              |
| `--max-concurrent-jobs` | int       | no       |           | Maximum number of this project's jobs allowed in the queue at once, or 0 for no limit. Submissions beyond this wait for a slot, so an iterated stage does not take over a shared cluster's queue. Unlimited by default. |
| `--description`         | str       | no       |           | Description.                                                                                                                                                                                                            |
| `--overwrite`, `-f`     | boolean   | no       | False     | Overwrite any existing environment with this name.                                                                                                                                                                      |
| `--no-commit`           | boolean   | no       | False     | Do not commit changes.                                                                                                                                                                                                  |
| `--no-check-host`       | boolean   | no       | False     | Don't check the host can be reached over SSH.                                                                                                                                                                           |

<a id="subcommand-new-create-pbs-env"></a>

#### `calkit new|create pbs-env`

Create a new PBS environment.

Usage:

```text
calkit new|create pbs-env [OPTIONS]
```

Options:

| Option                  | Type      | Required | Default   | Description                                                                                                                                                                                                             |
| ----------------------- | --------- | -------- | --------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`          | str       | yes      |           | Environment name.                                                                                                                                                                                                       |
| `--host`                | str       | no       | localhost | Host where PBS commands should run.                                                                                                                                                                                     |
| `--default-option`      | list[str] | no       |           | Default qsub option string (for example --default-option=-l --default-option=walltime=01:00:00). Repeat for multiple options.                                                                                           |
| `--default-setup`       | list[str] | no       |           | Default shell setup command to run before PBS jobs (for example 'module load julia/1.11'). Repeat for multiple commands.                                                                                                |
| `--max-concurrent-jobs` | int       | no       |           | Maximum number of this project's jobs allowed in the queue at once, or 0 for no limit. Submissions beyond this wait for a slot, so an iterated stage does not take over a shared cluster's queue. Unlimited by default. |
| `--description`         | str       | no       |           | Description.                                                                                                                                                                                                            |
| `--overwrite`, `-f`     | boolean   | no       | False     | Overwrite any existing environment with this name.                                                                                                                                                                      |
| `--no-commit`           | boolean   | no       | False     | Do not commit changes.                                                                                                                                                                                                  |
| `--no-check-host`       | boolean   | no       | False     | Don't check the host can be reached over SSH.                                                                                                                                                                           |

<a id="subcommand-new-create-uv-venv"></a>

#### `calkit new|create uv-venv`

Create a new uv virtual environment.

Usage:

```text
calkit new|create uv-venv [OPTIONS] [PACKAGES...]
```

Arguments:

| Argument   | Type      | Required | Default | Description                             |
| ---------- | --------- | -------- | ------- | --------------------------------------- |
| `packages` | list[str] | no       |         | Packages to include in the environment. |

Options:

| Option              | Type    | Required | Default          | Description                                                                                                  |
| ------------------- | ------- | -------- | ---------------- | ------------------------------------------------------------------------------------------------------------ |
| `--name`, `-n`      | str     | yes      |                  | Environment name.                                                                                            |
| `--path`            | str     | no       | requirements.txt | Path for requirements file.                                                                                  |
| `--prefix`          | str     | no       |                  | Prefix for environment location (defaults to .venv, or .calkit/envs/<name>/.venv if .venv is already taken). |
| `--python`, `-p`    | str     | no       |                  | Python version.                                                                                              |
| `--description`     | str     | no       |                  | Description.                                                                                                 |
| `--overwrite`, `-f` | boolean | no       | False            | Overwrite any existing environment with this name.                                                           |
| `--no-commit`       | boolean | no       | False            | Do not commit changes.                                                                                       |
| `--no-check`        | boolean | no       | False            | Do not check environment is up-to-date after creation.                                                       |

<a id="subcommand-new-create-venv"></a>

#### `calkit new|create venv`

Create a new Python virtual environment with venv.

Usage:

```text
calkit new|create venv [OPTIONS] PACKAGES...
```

Arguments:

| Argument   | Type      | Required | Default | Description                             |
| ---------- | --------- | -------- | ------- | --------------------------------------- |
| `packages` | list[str] | yes      |         | Packages to include in the environment. |

Options:

| Option              | Type    | Required | Default          | Description                                                                                                  |
| ------------------- | ------- | -------- | ---------------- | ------------------------------------------------------------------------------------------------------------ |
| `--name`, `-n`      | str     | yes      |                  | Environment name.                                                                                            |
| `--path`            | str     | no       | requirements.txt | Path for requirements file.                                                                                  |
| `--prefix`          | str     | no       |                  | Prefix for environment location (defaults to .venv, or .calkit/envs/<name>/.venv if .venv is already taken). |
| `--description`     | str     | no       |                  | Description.                                                                                                 |
| `--overwrite`, `-f` | boolean | no       | False            | Overwrite any existing environment with this name.                                                           |
| `--no-commit`       | boolean | no       | False            | Do not commit changes.                                                                                       |
| `--no-check`        | boolean | no       | False            | Do not check environment is up-to-date after creation.                                                       |

<a id="subcommand-new-create-pixi-env"></a>

#### `calkit new|create pixi-env`

Create a new pixi virtual environment.

Usage:

```text
calkit new|create pixi-env [OPTIONS] PACKAGES...
```

Arguments:

| Argument   | Type      | Required | Default | Description                             |
| ---------- | --------- | -------- | ------- | --------------------------------------- |
| `packages` | list[str] | yes      |         | Packages to include in the environment. |

Options:

| Option              | Type      | Required | Default | Description                                            |
| ------------------- | --------- | -------- | ------- | ------------------------------------------------------ |
| `--name`, `-n`      | str       | yes      |         | Environment name.                                      |
| `--pip`             | list[str] | no       |         | Packages to install with pip.                          |
| `--description`     | str       | no       |         | Description.                                           |
| `--platform`, `-p`  | list[str] | no       |         | Platform.                                              |
| `--overwrite`, `-f` | boolean   | no       | False   | Overwrite any existing environment with this name.     |
| `--no-commit`       | boolean   | no       | False   | Do not commit changes.                                 |
| `--no-check`        | boolean   | no       | False   | Do not check environment is up-to-date after creation. |

<a id="subcommand-new-create-julia-env"></a>

#### `calkit new|create julia-env`

Create a new Julia environment or add an existing one to calkit.yaml.

Usage:

```text
calkit new|create julia-env [OPTIONS] [PACKAGES...]
```

Arguments:

| Argument   | Type      | Required | Default | Description                                      |
| ---------- | --------- | -------- | ------- | ------------------------------------------------ |
| `packages` | list[str] | no       |         | Optional packages to include in the environment. |

Options:

| Option              | Type    | Required | Default | Description                                            |
| ------------------- | ------- | -------- | ------- | ------------------------------------------------------ |
| `--name`, `-n`      | str     | no       | main    | Environment name.                                      |
| `--path`            | str     | no       |         | Path for Project.toml file.                            |
| `--description`     | str     | no       |         | Description.                                           |
| `--julia`, `-j`     | str     | no       |         | Julia version. Auto-detected if not supplied.          |
| `--overwrite`, `-f` | boolean | no       | False   | Overwrite any existing environment with this name.     |
| `--no-commit`       | boolean | no       | False   | Do not commit changes.                                 |
| `--no-check`        | boolean | no       | False   | Do not check environment is up-to-date after creation. |

<a id="subcommand-new-create-renv"></a>

#### `calkit new|create renv`

Create a new R environment with renv.

Usage:

```text
calkit new|create renv [OPTIONS] [PACKAGES...]
```

Arguments:

| Argument   | Type      | Required | Default | Description                             |
| ---------- | --------- | -------- | ------- | --------------------------------------- |
| `packages` | list[str] | no       |         | Packages to include in the environment. |

Options:

| Option              | Type    | Required | Default | Description                                            |
| ------------------- | ------- | -------- | ------- | ------------------------------------------------------ |
| `--name`, `-n`      | str     | no       | main    | Environment name.                                      |
| `--path`            | str     | no       |         | Environment file path. Must end with 'DESCRIPTION'.    |
| `--r-version`, `-r` | str     | no       |         | R version.                                             |
| `--description`     | str     | no       |         | Description.                                           |
| `--overwrite`, `-f` | boolean | no       | False   | Overwrite any existing environment with this name.     |
| `--no-check`        | boolean | no       | False   | Do not check environment is up-to-date after creation. |
| `--no-commit`       | boolean | no       | False   | Do not commit changes.                                 |

<a id="subcommand-new-create-texlive-env"></a>

#### `calkit new|create texlive-env`

Create a new TeX Live environment, which builds LaTeX documents without Docker or a system TeX.

Usage:

```text
calkit new|create texlive-env [OPTIONS] [PACKAGES...]
```

Arguments:

| Argument   | Type      | Required | Default | Description                                                                                                 |
| ---------- | --------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------- |
| `packages` | list[str] | no       |         | TeX Live packages beyond the base set (pdfLaTeX, LuaLaTeX, latexmk); builds add what documents need anyway. |

Options:

| Option              | Type    | Required | Default | Description                                                                                             |
| ------------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`      | str     | no       | tex     | Environment name.                                                                                       |
| `--release`         | int     | no       |         | TeX Live release; defaults to the latest frozen one, written out so it only changes when you change it. |
| `--pandoc`          | str     | no       |         | Pandoc version to include, e.g., '3.12', for Markdown built into PDFs.                                  |
| `--description`     | str     | no       |         | Description.                                                                                            |
| `--overwrite`, `-f` | boolean | no       | False   | Overwrite an existing environment.                                                                      |
| `--no-check`        | boolean | no       | False   | Don't lock and install it now.                                                                          |
| `--no-commit`       | boolean | no       | False   | Do not commit changes.                                                                                  |

<a id="subcommand-new-create-matlab-env"></a>

#### `calkit new|create matlab-env`

Create a new MATLAB environment, with a locked MATLAB release, products, project paths, and packages.

Usage:

```text
calkit new|create matlab-env [OPTIONS] [PACKAGES...]
```

Arguments:

| Argument   | Type      | Required | Default | Description                                                                                   |
| ---------- | --------- | -------- | ------- | --------------------------------------------------------------------------------------------- |
| `packages` | list[str] | no       |         | Packages to install, e.g., 'chebfun', 'cvx@2.2.2', or 'owner/repo' for a GitHub repository's. |

Options:

| Option              | Type      | Required | Default | Description                                                                                                                                                               |
| ------------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`      | str       | no       | matlab  | Environment name.                                                                                                                                                         |
| `--release`, `-r`   | str       | no       |         | MATLAB release, e.g., 'R2025b', or releases allowed, e.g., '>=R2024b', locked to one; defaults to the one on the PATH, written out so it only changes when you change it. |
| `--product`, `-p`   | list[str] | no       |         | MATLAB product needed, e.g., 'Optimization Toolbox'. Can be given more than once.                                                                                         |
| `--add-path`        | list[str] | no       |         | Project directory to put on MATLAB's path, with its subdirectories. Can be given more than once.                                                                          |
| `--description`     | str       | no       |         | Description.                                                                                                                                                              |
| `--overwrite`, `-f` | boolean   | no       | False   | Overwrite an existing environment.                                                                                                                                        |
| `--no-check`        | boolean   | no       | False   | Don't lock and install it now.                                                                                                                                            |
| `--no-commit`       | boolean   | no       | False   | Do not commit changes.                                                                                                                                                    |

<a id="subcommand-new-create-octave-env"></a>

#### `calkit new|create octave-env`

Create a new Octave environment, with a locked Octave version, project paths, and packages from Octave's package index.

Usage:

```text
calkit new|create octave-env [OPTIONS] [PACKAGES...]
```

Arguments:

| Argument   | Type      | Required | Default | Description                                                             |
| ---------- | --------- | -------- | ------- | ----------------------------------------------------------------------- |
| `packages` | list[str] | no       |         | Packages from Octave's package index, e.g., 'signal' or 'signal@1.4.9'. |

Options:

| Option              | Type      | Required | Default | Description                                                                                                         |
| ------------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`      | str       | no       | octave  | Environment name.                                                                                                   |
| `--octave`          | str       | no       |         | Octave version, e.g., '10.3.0'; defaults to the one on the PATH, written out so it only changes when you change it. |
| `--add-path`        | list[str] | no       |         | Project directory to put on Octave's path, with its subdirectories. Can be given more than once.                    |
| `--description`     | str       | no       |         | Description.                                                                                                        |
| `--overwrite`, `-f` | boolean   | no       | False   | Overwrite an existing environment.                                                                                  |
| `--no-check`        | boolean   | no       | False   | Don't lock and install it now.                                                                                      |
| `--no-commit`       | boolean   | no       | False   | Do not commit changes.                                                                                              |

<a id="subcommand-new-create-nix-env"></a>

#### `calkit new|create nix-env`

Create a new Nix flake-based environment.

Usage:

```text
calkit new|create nix-env [OPTIONS] PACKAGES...
```

Arguments:

| Argument   | Type      | Required | Default | Description                                            |
| ---------- | --------- | -------- | ------- | ------------------------------------------------------ |
| `packages` | list[str] | yes      |         | Nixpkgs packages to include in the dev shell (e.g. R). |

Options:

| Option              | Type    | Required | Default                             | Description                                           |
| ------------------- | ------- | -------- | ----------------------------------- | ----------------------------------------------------- |
| `--name`, `-n`      | str     | yes      |                                     | Environment name.                                     |
| `--path`            | str     | no       |                                     | Flake file path. Must end with 'flake.nix'.           |
| `--nixpkgs-url`     | str     | no       | github:NixOS/nixpkgs/nixos-unstable | Flake input URL for nixpkgs.                          |
| `--description`     | str     | no       |                                     | Description.                                          |
| `--overwrite`, `-f` | boolean | no       | False                               | Overwrite any existing environment with this name.    |
| `--no-check`        | boolean | no       | False                               | Do not run 'nix flake lock' after creating the flake. |
| `--no-commit`       | boolean | no       | False                               | Do not commit changes.                                |

<a id="subcommand-new-create-status"></a>

#### `calkit new|create status`

Add a new project status to the log.

Usage:

```text
calkit new|create status [OPTIONS] STATUS
```

Arguments:

| Argument | Type                                    | Required | Default | Description                    |
| -------- | --------------------------------------- | -------- | ------- | ------------------------------ |
| `status` | choice(in-progress, on-hold, completed) | yes      |         | Current status of the project. |

Options:

| Option            | Type    | Required | Default | Description                              |
| ----------------- | ------- | -------- | ------- | ---------------------------------------- |
| `--message`, `-m` | str     | no       |         | Optional message describing the status.  |
| `--no-commit`     | boolean | no       | False   | Do not commit changes to the status log. |

<a id="subcommand-new-create-python-script-stage"></a>

#### `calkit new|create python-script-stage`

Add a stage to the pipeline that runs a Python script.

Usage:

```text
calkit new|create python-script-stage [OPTIONS]
```

Options:

| Option                         | Type      | Required | Default | Description                                                                                                    |
| ------------------------------ | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`                 | str       | yes      |         | Stage name, typically kebab-case.                                                                              |
| `--environment`, `-e`          | str       | yes      |         | Environment to use to run the stage.                                                                           |
| `--script-path`, `-s`          | str       | yes      |         | Path to script.                                                                                                |
| `--arg`                        | list[str] | no       |         | Argument to pass to the script.                                                                                |
| `--input`, `-i`                | list[str] | no       |         | A path on which the stage depends.                                                                             |
| `--output`, `-o`               | list[str] | no       |         | A path that is produced by the stage.                                                                          |
| `--out-git`                    | list[str] | no       |         | An output that should be stored with Git instead of DVC.                                                       |
| `--out-git-no-delete`          | list[str] | no       |         | An output that should be tracked with Git instead of DVC, and also should not be deleted before running stage. |
| `--out-no-delete`              | list[str] | no       |         | An output that should not be deleted before running.                                                           |
| `--out-no-store`               | list[str] | no       |         | An output that should not be stored in version control.                                                        |
| `--out-no-store-no-delete`     | list[str] | no       |         | An output that should not be stored in version control, and should not be deleted before running.              |
| `--iter`                       | str,str   | no       |         | Iterate over an argument with a comma-separated list, e.g., --iter-arg var_name val1,val2,val3.                |
| `--overwrite`, `--force`, `-f` | boolean   | no       | False   | Overwrite an existing stage with this name if necessary.                                                       |
| `--no-check`                   | boolean   | no       | False   | Do not check if the target, deps, environment, etc., exist.                                                    |
| `--no-commit`                  | boolean   | no       | False   | Do not commit changes to Git.                                                                                  |

<a id="subcommand-new-create-julia-script-stage"></a>

#### `calkit new|create julia-script-stage`

Add a stage to the pipeline that runs a Julia script.

Usage:

```text
calkit new|create julia-script-stage [OPTIONS]
```

Options:

| Option                         | Type      | Required | Default | Description                                                                                                    |
| ------------------------------ | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`                 | str       | yes      |         | Stage name, typically kebab-case.                                                                              |
| `--environment`, `-e`          | str       | yes      |         | Environment to use to run the stage.                                                                           |
| `--script-path`, `-s`          | str       | yes      |         | Path to script.                                                                                                |
| `--input`, `-i`                | list[str] | no       |         | A path on which the stage depends.                                                                             |
| `--output`, `-o`               | list[str] | no       |         | A path that is produced by the stage.                                                                          |
| `--out-git`                    | list[str] | no       |         | An output that should be stored with Git instead of DVC.                                                       |
| `--out-git-no-delete`          | list[str] | no       |         | An output that should be tracked with Git instead of DVC, and also should not be deleted before running stage. |
| `--out-no-delete`              | list[str] | no       |         | An output that should not be deleted before running.                                                           |
| `--out-no-store`               | list[str] | no       |         | An output that should not be stored in version control.                                                        |
| `--out-no-store-no-delete`     | list[str] | no       |         | An output that should not be stored in version control, and should not be deleted before running.              |
| `--iter`                       | str,str   | no       |         | Iterate over an argument with a comma-separated list, e.g., --iter-arg var_name val1,val2,val3.                |
| `--overwrite`, `--force`, `-f` | boolean   | no       | False   | Overwrite an existing stage with this name if necessary.                                                       |
| `--no-check`                   | boolean   | no       | False   | Do not check if the target, deps, environment, etc., exist.                                                    |
| `--no-commit`                  | boolean   | no       | False   | Do not commit changes to Git.                                                                                  |

<a id="subcommand-new-create-matlab-script-stage"></a>

#### `calkit new|create matlab-script-stage`

Add a stage to the pipeline that runs a MATLAB script.

Usage:

```text
calkit new|create matlab-script-stage [OPTIONS]
```

Options:

| Option                         | Type      | Required | Default | Description                                                                                                    |
| ------------------------------ | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`                 | str       | yes      |         | Stage name, typically kebab-case.                                                                              |
| `--environment`, `-e`          | str       | yes      |         | Environment to use to run the stage.                                                                           |
| `--script-path`, `-s`          | str       | yes      |         | Path to script.                                                                                                |
| `--input`, `-i`                | list[str] | no       |         | A path on which the stage depends.                                                                             |
| `--output`, `-o`               | list[str] | no       |         | A path that is produced by the stage.                                                                          |
| `--out-git`                    | list[str] | no       |         | An output that should be stored with Git instead of DVC.                                                       |
| `--out-git-no-delete`          | list[str] | no       |         | An output that should be tracked with Git instead of DVC, and also should not be deleted before running stage. |
| `--out-no-delete`              | list[str] | no       |         | An output that should not be deleted before running.                                                           |
| `--out-no-store`               | list[str] | no       |         | An output that should not be stored in version control.                                                        |
| `--out-no-store-no-delete`     | list[str] | no       |         | An output that should not be stored in version control, and should not be deleted before running.              |
| `--overwrite`, `--force`, `-f` | boolean   | no       | False   | Overwrite an existing stage with this name if necessary.                                                       |
| `--no-check`                   | boolean   | no       | False   | Do not check if the target, deps, environment, etc., exist.                                                    |
| `--no-commit`                  | boolean   | no       | False   | Do not commit changes to Git.                                                                                  |

<a id="subcommand-new-create-latex-stage"></a>

#### `calkit new|create latex-stage`

Add a stage to the pipeline that compiles a LaTeX document.

Usage:

```text
calkit new|create latex-stage [OPTIONS]
```

Options:

| Option                         | Type      | Required | Default | Description                                                                                                    |
| ------------------------------ | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`                 | str       | yes      |         | Stage name, typically kebab-case.                                                                              |
| `--environment`, `-e`          | str       | yes      |         | Environment to use to run the stage.                                                                           |
| `--target`                     | str       | yes      |         | Target .tex file path.                                                                                         |
| `--output-dir`                 | str       | no       |         | Directory for the compiled PDF (passed to latexmk as -outdir). Ignored when a latexmkrc is provided.           |
| `--aux-dir`                    | str       | no       |         | Directory for auxiliary files (passed to latexmk as -auxdir). Ignored when a latexmkrc is provided.            |
| `--latexmkrc`                  | str       | no       |         | Path to a latexmkrc file for compilation.                                                                      |
| `--latexmk-arg`                | list[str] | no       |         | Extra argument passed through to latexmk. Repeat the option to pass more than one.                             |
| `--input`, `-i`                | list[str] | no       |         | A path on which the stage depends.                                                                             |
| `--no-detect-inputs`           | boolean   | no       | False   | Don't add the class, style, bibliography, and figure files the document reads as inputs.                       |
| `--output`, `-o`               | list[str] | no       |         | A path that is produced by the stage.                                                                          |
| `--out-git`                    | list[str] | no       |         | An output that should be stored with Git instead of DVC.                                                       |
| `--out-git-no-delete`          | list[str] | no       |         | An output that should be tracked with Git instead of DVC, and also should not be deleted before running stage. |
| `--out-no-delete`              | list[str] | no       |         | An output that should not be deleted before running.                                                           |
| `--out-no-store`               | list[str] | no       |         | An output that should not be stored in version control.                                                        |
| `--out-no-store-no-delete`     | list[str] | no       |         | An output that should not be stored in version control, and should not be deleted before running.              |
| `--overwrite`, `--force`, `-f` | boolean   | no       | False   | Overwrite an existing stage with this name if necessary.                                                       |
| `--no-check`                   | boolean   | no       | False   | Do not check if the target, deps, environment, etc., exist.                                                    |
| `--no-commit`                  | boolean   | no       | False   | Do not commit changes to Git.                                                                                  |

<a id="subcommand-new-create-markdown-stage"></a>

#### `calkit new|create markdown-stage`

Add a stage to the pipeline from a Markdown file: its annotated code blocks, and optionally a PDF of it.

Usage:

```text
calkit new|create markdown-stage [OPTIONS]
```

Options:

| Option                         | Type      | Required | Default | Description                                                                                              |
| ------------------------------ | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`                 | str       | yes      |         | Stage name, typically kebab-case.                                                                        |
| `--target`                     | str       | yes      |         | Target Markdown file path.                                                                               |
| `--environment`, `-e`          | str       | no       |         | Environment for code blocks that don't name one.                                                         |
| `--pdf`                        | boolean   | no       | False   | Also build it into a PDF with pandoc and LaTeX.                                                          |
| `--pdf-env`                    | str       | no       |         | Environment for the PDF; by default the project's TeX Live environment, with pandoc added, or a new one. |
| `--pdf-path`                   | str       | no       |         | Where to write the PDF, beside it by default.                                                            |
| `--input`, `-i`                | list[str] | no       |         | A path on which the stage depends.                                                                       |
| `--overwrite`, `--force`, `-f` | boolean   | no       | False   | Overwrite an existing stage with this name if necessary.                                                 |
| `--no-check`                   | boolean   | no       | False   | Do not check if the target, deps, environment, etc., exist.                                              |
| `--no-commit`                  | boolean   | no       | False   | Do not commit changes to Git.                                                                            |

<a id="subcommand-new-create-typst-stage"></a>

#### `calkit new|create typst-stage`

Add a stage to the pipeline that compiles a Typst document.

What it reads with Calkit's library, or with Typst's own functions given a path, and the Typst files it loads, are inputs without being listed.

Usage:

```text
calkit new|create typst-stage [OPTIONS]
```

Options:

| Option                         | Type      | Required | Default | Description                                                                                                    |
| ------------------------------ | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`                 | str       | yes      |         | Stage name, typically kebab-case.                                                                              |
| `--environment`, `-e`          | str       | yes      |         | Environment to use to run the stage.                                                                           |
| `--target`                     | str       | yes      |         | Target .typ file path.                                                                                         |
| `--pdf`                        | str       | no       |         | Path to write the PDF to, beside it by default.                                                                |
| `--typst-arg`                  | list[str] | no       |         | Extra argument for 'typst compile'. Repeat the option to pass more than one.                                   |
| `--input`, `-i`                | list[str] | no       |         | A path on which the stage depends.                                                                             |
| `--output`, `-o`               | list[str] | no       |         | A path that is produced by the stage.                                                                          |
| `--out-git`                    | list[str] | no       |         | An output that should be stored with Git instead of DVC.                                                       |
| `--out-git-no-delete`          | list[str] | no       |         | An output that should be tracked with Git instead of DVC, and also should not be deleted before running stage. |
| `--out-no-delete`              | list[str] | no       |         | An output that should not be deleted before running.                                                           |
| `--out-no-store`               | list[str] | no       |         | An output that should not be stored in version control.                                                        |
| `--out-no-store-no-delete`     | list[str] | no       |         | An output that should not be stored in version control, and should not be deleted before running.              |
| `--overwrite`, `--force`, `-f` | boolean   | no       | False   | Overwrite an existing stage with this name if necessary.                                                       |
| `--no-check`                   | boolean   | no       | False   | Do not check if the target, deps, environment, etc., exist.                                                    |
| `--no-commit`                  | boolean   | no       | False   | Do not commit changes to Git.                                                                                  |

<a id="subcommand-new-create-quarto-stage"></a>

#### `calkit new|create quarto-stage`

Add a stage to the pipeline that renders a Quarto document.

Usage:

```text
calkit new|create quarto-stage [OPTIONS]
```

Options:

| Option                         | Type      | Required | Default | Description                                                                                                    |
| ------------------------------ | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`                 | str       | yes      |         | Stage name, typically kebab-case.                                                                              |
| `--environment`, `-e`          | str       | yes      |         | Environment to use to run the stage.                                                                           |
| `--target`                     | str       | yes      |         | Target .qmd file path.                                                                                         |
| `--to`                         | str       | no       |         | Output format, e.g., 'pdf', or what its front matter says by default.                                          |
| `--quarto-arg`                 | list[str] | no       |         | Extra argument for 'quarto render'. Repeat the option to pass more than one.                                   |
| `--input`, `-i`                | list[str] | no       |         | A path on which the stage depends.                                                                             |
| `--output`, `-o`               | list[str] | no       |         | A path that is produced by the stage.                                                                          |
| `--out-git`                    | list[str] | no       |         | An output that should be stored with Git instead of DVC.                                                       |
| `--out-git-no-delete`          | list[str] | no       |         | An output that should be tracked with Git instead of DVC, and also should not be deleted before running stage. |
| `--out-no-delete`              | list[str] | no       |         | An output that should not be deleted before running.                                                           |
| `--out-no-store`               | list[str] | no       |         | An output that should not be stored in version control.                                                        |
| `--out-no-store-no-delete`     | list[str] | no       |         | An output that should not be stored in version control, and should not be deleted before running.              |
| `--overwrite`, `--force`, `-f` | boolean   | no       | False   | Overwrite an existing stage with this name if necessary.                                                       |
| `--no-check`                   | boolean   | no       | False   | Do not check if the target, deps, environment, etc., exist.                                                    |
| `--no-commit`                  | boolean   | no       | False   | Do not commit changes to Git.                                                                                  |

<a id="subcommand-new-create-myst-stage"></a>

#### `calkit new|create myst-stage`

Add a stage to the pipeline that builds a MyST project, or one document in it.

Usage:

```text
calkit new|create myst-stage [OPTIONS]
```

Options:

| Option                         | Type      | Required | Default | Description                                                                                                    |
| ------------------------------ | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`                 | str       | yes      |         | Stage name, typically kebab-case.                                                                              |
| `--environment`, `-e`          | str       | yes      |         | Environment to use to run the stage.                                                                           |
| `--target`                     | str       | yes      |         | The MyST project's folder, its myst.yml, or a document in it to build alone.                                   |
| `--myst-arg`                   | list[str] | no       |         | Extra argument for 'myst build', e.g., '--pdf'. Repeat the option to pass more than one.                       |
| `--input`, `-i`                | list[str] | no       |         | A path on which the stage depends.                                                                             |
| `--output`, `-o`               | list[str] | no       |         | A path that is produced by the stage.                                                                          |
| `--out-git`                    | list[str] | no       |         | An output that should be stored with Git instead of DVC.                                                       |
| `--out-git-no-delete`          | list[str] | no       |         | An output that should be tracked with Git instead of DVC, and also should not be deleted before running stage. |
| `--out-no-delete`              | list[str] | no       |         | An output that should not be deleted before running.                                                           |
| `--out-no-store`               | list[str] | no       |         | An output that should not be stored in version control.                                                        |
| `--out-no-store-no-delete`     | list[str] | no       |         | An output that should not be stored in version control, and should not be deleted before running.              |
| `--overwrite`, `--force`, `-f` | boolean   | no       | False   | Overwrite an existing stage with this name if necessary.                                                       |
| `--no-check`                   | boolean   | no       | False   | Do not check if the target, deps, environment, etc., exist.                                                    |
| `--no-commit`                  | boolean   | no       | False   | Do not commit changes to Git.                                                                                  |

<a id="subcommand-new-create-mermaid-stage"></a>

#### `calkit new|create mermaid-stage`

Add a stage to the pipeline that draws a Mermaid diagram.

Usage:

```text
calkit new|create mermaid-stage [OPTIONS]
```

Options:

| Option                         | Type    | Required | Default | Description                                                                             |
| ------------------------------ | ------- | -------- | ------- | --------------------------------------------------------------------------------------- |
| `--name`, `-n`                 | str     | yes      |         | Stage name, typically kebab-case.                                                       |
| `--source`                     | str     | yes      |         | Mermaid file to draw, e.g., a .mmd.                                                     |
| `--output`, `-o`               | str     | yes      |         | File to draw to: a PDF, SVG, or PNG.                                                    |
| `--environment`, `-e`          | str     | no       | mermaid | npm or Bun environment with the Mermaid CLI, created as an npm one if it doesn't exist. |
| `--config`                     | str     | no       |         | Mermaid configuration JSON file.                                                        |
| `--overwrite`, `--force`, `-f` | boolean | no       | False   | Overwrite an existing stage with this name if necessary.                                |
| `--no-check`                   | boolean | no       | False   | Do not check if the target, deps, environment, etc., exist.                             |
| `--no-commit`                  | boolean | no       | False   | Do not commit changes to Git.                                                           |

<a id="subcommand-new-create-jupyter-notebook-stage"></a>

#### `calkit new|create jupyter-notebook-stage`

Add a stage to the pipeline that runs a Jupyter notebook.

Usage:

```text
calkit new|create jupyter-notebook-stage [OPTIONS]
```

Options:

| Option                         | Type                   | Required | Default | Description                                                                                                    |
| ------------------------------ | ---------------------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`                 | str                    | yes      |         | Stage name, typically kebab-case.                                                                              |
| `--environment`, `-e`          | str                    | yes      |         | Environment to use to run the stage.                                                                           |
| `--notebook-path`              | str                    | yes      |         | Path to notebook.                                                                                              |
| `--input`, `-i`                | list[str]              | no       |         | A path on which the stage depends.                                                                             |
| `--output`, `-o`               | list[str]              | no       |         | A path that is produced by the stage.                                                                          |
| `--out-git`                    | list[str]              | no       |         | An output that should be stored with Git instead of DVC.                                                       |
| `--out-git-no-delete`          | list[str]              | no       |         | An output that should be tracked with Git instead of DVC, and also should not be deleted before running stage. |
| `--out-no-delete`              | list[str]              | no       |         | An output that should not be deleted before running.                                                           |
| `--out-no-store`               | list[str]              | no       |         | An output that should not be stored in version control.                                                        |
| `--out-no-store-no-delete`     | list[str]              | no       |         | An output that should not be stored in version control, and should not be deleted before running.              |
| `--html-storage`               | choice(git, dvc, None) | no       | dvc     | In what system to store the HTML output of the notebook.                                                       |
| `--cleaned-ipynb-storage`      | choice(git, dvc, None) | no       | git     | In what system to store the cleaned ipynb output of the notebook.                                              |
| `--executed-ipynb-storage`     | choice(git, dvc, None) | no       | dvc     | In what system to store the executed ipynb output of the notebook.                                             |
| `--overwrite`, `--force`, `-f` | boolean                | no       | False   | Overwrite an existing stage with this name if necessary.                                                       |
| `--no-check`                   | boolean                | no       | False   | Do not check if the target, deps, environment, etc., exist.                                                    |
| `--no-commit`                  | boolean                | no       | False   | Do not commit changes to Git.                                                                                  |

<a id="subcommand-new-create-release"></a>

#### `calkit new|create release`

Create a new release.

Usage:

```text
calkit new|create release [OPTIONS] [PATHS...]
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                        |
| -------- | --------- | -------- | ------- | ---------------------------------------------------------------------------------- |
| `paths`  | list[str] | no       |         | The path to release; '.' for a project release. A GitHub release can take several. |

Options:

| Option                                  | Type      | Required | Default | Description                                                                                                                                                                                                                                         |
| --------------------------------------- | --------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`                          | str       | yes      |         | A name for the release, typically kebab-case or a semantic version. Will be used for the Git tag and GitHub release title.                                                                                                                          |
| `--kind`                                | str       | no       |         | What kind of release to create. Will attempt to infer from path if not provided.                                                                                                                                                                    |
| `--title`                               | str       | no       |         | Title for the release where it's published. By default, an archive's record takes the title of what's released, and a GitHub release that title and the release name, or the name alone.                                                            |
| `--description`, `--desc`               | str       | no       |         | A description of the release. Will be auto-generated if not provided.                                                                                                                                                                               |
| `--date`                                | str       | no       |         | Release date. Will default to today.                                                                                                                                                                                                                |
| `--pipeline`                            | boolean   | no       | False   | Include everything needed to reproduce the released path, i.e., the pipeline, its lock file, and the stages, inputs, and environments the path depends on. Stages unrelated to the path are left out.                                               |
| `--kit`                                 | boolean   | no       | False   | Embed a kit in the released file (what makes it, so it can be unpacked into a project); see 'calkit new kit'.                                                                                                                                       |
| `--no-docker-images`                    | boolean   | no       | False   | Do not archive the project's Docker images in the release.                                                                                                                                                                                          |
| `--dry-run`                             | boolean   | no       | False   | Only print actions that would be taken but don't take them.                                                                                                                                                                                         |
| `--no-commit`                           | boolean   | no       | False   | Do not commit changes to Git repo.                                                                                                                                                                                                                  |
| `--no-push`                             | boolean   | no       | False   | Do not push to Git remote.                                                                                                                                                                                                                          |
| `--internal`                            | boolean   | no       | False   | Create an internal release that is not published to an archival service. Still creates a Git tag and release record in calkit.yaml, but does not upload files or create a GitHub release.                                                           |
| `--no-github`                           | boolean   | no       | False   | Do not create a GitHub release.                                                                                                                                                                                                                     |
| `--to`                                  | str       | no       |         | Where to release to: an archival service (zenodo or caltechdata), or github, for a GitHub release with the paths as its files and no DOI; ignored for --internal releases. If not specified, default_archival_service from the config will be used. |
| `--draft`                               | boolean   | no       | False   | Create draft record with reserved DOI but do not publish.                                                                                                                                                                                           |
| `--github-latest`, `--no-github-latest` | boolean   | no       |         | With --to github, whether to mark the release as the repo's latest. By default, only a project release is.                                                                                                                                          |
| `--license`                             | list[str] | no       |         | License ID (from https://spdx.org/licenses). Multiple can be specified. Will try to infer from LICENSE file, if present.                                                                                                                            |
| `--verbose`, `-v`                       | boolean   | no       | False   | Print verbose output.                                                                                                                                                                                                                               |

<a id="subcommand-new-create-workspace"></a>

#### `calkit new|create workspace`

Create another workspace for this project, e.g., to work on a change without disturbing this one.

It's a Git worktree that shares the main checkout's DVC cache, so its data is checked out without being pulled again.

Usage:

```text
calkit new|create workspace [OPTIONS] BRANCH
```

Arguments:

| Argument | Type | Required | Default | Description                                                                                        |
| -------- | ---- | -------- | ------- | -------------------------------------------------------------------------------------------------- |
| `branch` | str  | yes      |         | The branch to work on there, created from the current commit unless it exists here or on a remote. |

Options:

| Option   | Type | Required | Default | Description                                                                  |
| -------- | ---- | -------- | ------- | ---------------------------------------------------------------------------- |
| `--path` | str  | no       |         | Where to put it; defaults to beside this one, named after it and the branch. |
| `--from` | str  | no       |         | What to start a new branch from, e.g., another branch.                       |

<a id="subcommand-new-create-kit"></a>

#### `calkit new|create kit`

Write a copy of a figure or document with a kit embedded.

The kit holds what makes the file (stages, scripts, environments, and data that fits) so anyone with the copy can see what made it with 'calkit describe', open it as a project with 'calkit open kit', or rerun it with 'calkit check kit'. Works with PNG, PDF, SVG, and HTML files.

It's recorded as a Git tag at the commit it came from, which is pushed, so 'calkit list kits' shows what's been shared and the commit stays available.

Usage:

```text
calkit new|create kit [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description                            |
| -------- | ---- | -------- | ------- | -------------------------------------- |
| `path`   | str  | yes      |         | Path of a figure or document to share. |

Options:

| Option                 | Type    | Required | Default | Description                                                                                                                                |
| ---------------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| `--output`, `-o`       | str     | no       |         | Where to write the copy; defaults to NAME.calkit.EXT here.                                                                                 |
| `--max-size`           | str     | no       |         | Largest the kit may grow, e.g., 500KB or 20MB; data that doesn't fit is left out. Defaults to the file's size or 1MB, whichever is bigger. |
| `--no-data`            | boolean | no       | False   | Leave out all data, so the kit holds only the recipe.                                                                                      |
| `--force`, `-f`        | boolean | no       | False   | Create it even if the pipeline is out of date or there are uncommitted changes, which leave it unrecorded.                                 |
| `--no-record`          | boolean | no       | False   | Don't record it as a Git tag, or push that tag.                                                                                            |
| `--to-clipboard`, `-c` | boolean | no       | False   | Copy it to the clipboard, to paste into a chat or email.                                                                                   |

<a id="command-group-delete-rm"></a>

### `calkit delete|rm`

Delete a Calkit object.

| Command                                      | Description                                                                                                           |
| -------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| [`question`](#subcommand-delete-rm-question) | Remove a question by its 1-based index.                                                                               |
| [`release`](#subcommand-delete-rm-release)   | Delete a draft release, from its archival service too.                                                                |
| [`comment`](#subcommand-delete-rm-comment)   | Delete a review comment thread and its replies, or for a PDF, the numbered comment in its review file with this --id. |

<a id="subcommand-delete-rm-question"></a>

#### `calkit delete|rm question`

Remove a question by its 1-based index.

Usage:

```text
calkit delete|rm question INDEX
```

Arguments:

| Argument | Type | Required | Default | Description                                                            |
| -------- | ---- | -------- | ------- | ---------------------------------------------------------------------- |
| `index`  | int  | yes      |         | 1-based index of the question to remove (see `calkit list questions`). |

<a id="subcommand-delete-rm-release"></a>

#### `calkit delete|rm release`

Delete a draft release, from its archival service too.

Usage:

```text
calkit delete|rm release [OPTIONS] NAME
```

Arguments:

| Argument | Type | Required | Default | Description   |
| -------- | ---- | -------- | ------- | ------------- |
| `name`   | str  | yes      |         | Release name. |

Options:

| Option        | Type    | Required | Default | Description                        |
| ------------- | ------- | -------- | ------- | ---------------------------------- |
| `--no-commit` | boolean | no       | False   | Do not commit changes to Git repo. |

<a id="subcommand-delete-rm-comment"></a>

#### `calkit delete|rm comment`

Delete a review comment thread and its replies, or for a PDF, the numbered comment in its review file with this --id.

Usage:

```text
calkit delete|rm comment [OPTIONS] [PATH]
```

Arguments:

| Argument | Type | Required | Default | Description                                  |
| -------- | ---- | -------- | ------- | -------------------------------------------- |
| `path`   | str  | no       |         | File the thread is in, if not found by --id. |

Options:

| Option         | Type | Required | Default | Description                                                         |
| -------------- | ---- | -------- | ------- | ------------------------------------------------------------------- |
| `--id`         | str  | no       |         | ID of the thread, which finds it in any of the project's documents. |
| `--line`, `-l` | int  | no       |         | Number of any line in the thread.                                   |

<a id="command-group-rename-mv"></a>

### `calkit rename|mv`

Rename or move something, updating what refers to it, e.g., 'calkit mv old.csv new.csv'.

| Command                                                     | Description                                                           |
| ----------------------------------------------------------- | --------------------------------------------------------------------- |
| [`path`](#subcommand-rename-mv-path)                        | Move or rename a file or folder, updating what refers to it.          |
| [`subproject`](#subcommand-rename-mv-subproject)            | Rename a subproject by moving its folder, updating what refers to it. |
| [`stage`](#subcommand-rename-mv-stage)                      | Rename a pipeline stage, updating what refers to it.                  |
| [`environment\|env`](#subcommand-rename-mv-environment-env) | Rename an environment, updating what refers to it.                    |

<a id="subcommand-rename-mv-path"></a>

#### `calkit rename|mv path`

Move or rename a file or folder, updating what refers to it.

It's moved with Git or DVC if either tracks it, and its paths are updated in calkit.yaml, e.g., stages' scripts, inputs, and outputs, figures, publications, and the showcase, and in the LaTeX documents stages build, e.g., in `\ckfigure` and `\includegraphics`. Moving a document's source also moves the PDF it's built into.

`path` can be left out, e.g., `calkit mv old.csv new.csv`. A subproject is renamed by moving its folder, which also changes its name if it's named after the folder. What a project and its subprojects refer to is updated in all of them.

A stage's code writes its outputs, so moving one takes `--force`, and changing the code to write it where it's moved.

Usage:

```text
calkit rename|mv path [OPTIONS] SRC DST
```

Arguments:

| Argument | Type | Required | Default | Description                       |
| -------- | ---- | -------- | ------- | --------------------------------- |
| `src`    | str  | yes      |         | File or folder to move.           |
| `dst`    | str  | yes      |         | New path, or folder to move into. |

Options:

| Option               | Type    | Required | Default | Description                                                       |
| -------------------- | ------- | -------- | ------- | ----------------------------------------------------------------- |
| `--force`, `-f`      | boolean | no       | False   | Move even if a stage writes it; its code must be changed by hand. |
| `--dry-run`, `--dry` | boolean | no       | False   | Show what would change without changing anything.                 |
| `--no-commit`        | boolean | no       | False   | Do not commit changes.                                            |

<a id="subcommand-rename-mv-subproject"></a>

#### `calkit rename|mv subproject`

Rename a subproject by moving its folder, updating what refers to it.

This is the same as `calkit rename path`, after checking that it's a subproject.

Usage:

```text
calkit rename|mv subproject [OPTIONS] OLD NEW
```

Arguments:

| Argument | Type | Required | Default | Description               |
| -------- | ---- | -------- | ------- | ------------------------- |
| `old`    | str  | yes      |         | Folder of the subproject. |
| `new`    | str  | yes      |         | New folder.               |

Options:

| Option               | Type    | Required | Default | Description                                       |
| -------------------- | ------- | -------- | ------- | ------------------------------------------------- |
| `--dry-run`, `--dry` | boolean | no       | False   | Show what would change without changing anything. |
| `--no-commit`        | boolean | no       | False   | Do not commit changes.                            |

<a id="subcommand-rename-mv-stage"></a>

#### `calkit rename|mv stage`

Rename a pipeline stage, updating what refers to it.

Its runs are renamed in dvc.lock and .calkit/stage-runs.json too, along with the files Calkit keeps for it, e.g., its scheduler logs, so it isn't rerun.

Usage:

```text
calkit rename|mv stage [OPTIONS] OLD NEW
```

Arguments:

| Argument | Type | Required | Default | Description        |
| -------- | ---- | -------- | ------- | ------------------ |
| `old`    | str  | yes      |         | Name of the stage. |
| `new`    | str  | yes      |         | New name.          |

Options:

| Option               | Type    | Required | Default | Description                                       |
| -------------------- | ------- | -------- | ------- | ------------------------------------------------- |
| `--dry-run`, `--dry` | boolean | no       | False   | Show what would change without changing anything. |
| `--no-commit`        | boolean | no       | False   | Do not commit changes.                            |

<a id="subcommand-rename-mv-environment-env"></a>

#### `calkit rename|mv environment|env`

Rename an environment, updating what refers to it.

Stages using it are updated, including as part of another, e.g., 'cluster:main', as are other environments and notebooks. Its lock file is moved, and its stages' runs updated in dvc.lock and .calkit/stage-runs.json, so they aren't rerun, unless it's an option of a switch or they use its name for something else.

Usage:

```text
calkit rename|mv environment|env [OPTIONS] OLD NEW
```

Arguments:

| Argument | Type | Required | Default | Description              |
| -------- | ---- | -------- | ------- | ------------------------ |
| `old`    | str  | yes      |         | Name of the environment. |
| `new`    | str  | yes      |         | New name.                |

Options:

| Option               | Type    | Required | Default | Description                                       |
| -------------------- | ------- | -------- | ------- | ------------------------------------------------- |
| `--dry-run`, `--dry` | boolean | no       | False   | Show what would change without changing anything. |
| `--no-commit`        | boolean | no       | False   | Do not commit changes.                            |

<a id="command-group-notebooks-nb"></a>

### `calkit notebooks|nb`

Work with computational notebooks.

| Command                                                             | Description                                                                           |
| ------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| [`clean`](#subcommand-notebooks-nb-clean)                           | Clean notebook and place a copy in the cleaned notebooks directory.                   |
| [`clean-all`](#subcommand-notebooks-nb-clean-all)                   | Clean all notebooks in the pipeline.                                                  |
| [`check-kernel`](#subcommand-notebooks-nb-check-kernel)             | Check that an environment has a registered Jupyter kernel.                            |
| [`execute`](#subcommand-notebooks-nb-execute)                       | Execute notebook and place a copy in the relevant directory.                          |
| [`add-output`](#subcommand-notebooks-nb-add-output)                 | Save a value, figure, or table from a cell each time the pipeline runs the notebook.  |
| [`remove-output`](#subcommand-notebooks-nb-remove-output)           | Stop saving a value, figure, or table from a notebook's cell.                         |
| [`outputs`](#subcommand-notebooks-nb-outputs)                       | List values, figures, and tables saved from a notebook's cells, and how to cite each. |
| [`export-marimo-wasm`](#subcommand-notebooks-nb-export-marimo-wasm) | Export a marimo notebook to a WebAssembly app.                                        |

<a id="subcommand-notebooks-nb-clean"></a>

#### `calkit notebooks|nb clean`

Clean notebook and place a copy in the cleaned notebooks directory.

This can be useful to use as a preprocessing DVC stage to use a clean notebook as a dependency for a stage that caches and executed notebook.

Usage:

```text
calkit notebooks|nb clean [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `path`   | str  | yes      |         |             |

Options:

| Option          | Type    | Required | Default | Description          |
| --------------- | ------- | -------- | ------- | -------------------- |
| `--quiet`, `-q` | boolean | no       | False   | Do not print output. |

<a id="subcommand-notebooks-nb-clean-all"></a>

#### `calkit notebooks|nb clean-all`

Clean all notebooks in the pipeline.

Usage:

```text
calkit notebooks|nb clean-all [OPTIONS]
```

Options:

| Option          | Type    | Required | Default | Description          |
| --------------- | ------- | -------- | ------- | -------------------- |
| `--quiet`, `-q` | boolean | no       | False   | Do not print output. |

<a id="subcommand-notebooks-nb-check-kernel"></a>

#### `calkit notebooks|nb check-kernel`

Check that an environment has a registered Jupyter kernel.

Usage:

```text
calkit notebooks|nb check-kernel [OPTIONS]
```

Options:

| Option                         | Type    | Required | Default | Description                                                                              |
| ------------------------------ | ------- | -------- | ------- | ---------------------------------------------------------------------------------------- |
| `--environment`, `--env`, `-e` | str     | yes      |         | Environment name in which to run the notebook.                                           |
| `--no-check`                   | boolean | no       | False   | Do not check environment before executing.                                               |
| `--language`, `-l`             | str     | no       |         | Notebook language; if 'matlab', MATLAB kernel must be available in environment.          |
| `--verbose`, `-v`              | boolean | no       | False   | Print verbose output.                                                                    |
| `--json`                       | boolean | no       | False   | Output result as JSON.                                                                   |
| `--auto-add-deps`              | boolean | no       | False   | Automatically install missing kernel dependencies (e.g., IJulia for Julia environments). |

<a id="subcommand-notebooks-nb-execute"></a>

#### `calkit notebooks|nb execute`

Execute notebook and place a copy in the relevant directory.

This can be useful to use as a preprocessing DVC stage to use a clean notebook as a dependency for a stage that caches and executed notebook.

Usage:

```text
calkit notebooks|nb execute [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `path`   | str  | yes      |         |             |

Options:

| Option                  | Type      | Required | Default  | Description                                                                                                                                                                                              |
| ----------------------- | --------- | -------- | -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--environment`, `-e`   | str       | no       |          | Name or path to the spec of the environment in which to run the notebook.                                                                                                                                |
| `--to`                  | list[str] | no       | notebook | Output format ('html' or 'notebook').                                                                                                                                                                    |
| `--no-check`            | boolean   | no       | False    | Do not check environment before executing.                                                                                                                                                               |
| `--param`, `-p`         | list[str] | no       |          | Parameter to pass to the notebook in key=value format.                                                                                                                                                   |
| `--params-json`, `-j`   | str       | no       |          | JSON string to parse as parameters to pass to the notebook.                                                                                                                                              |
| `--params-base64`, `-b` | str       | no       |          | Base64-encoded JSON string to parse as parameters to pass to the notebook.                                                                                                                               |
| `--language`, `-l`      | str       | no       |          | Notebook language; if 'matlab', MATLAB kernel must be available in environment.                                                                                                                          |
| `--no-replace`          | boolean   | no       | False    | Do not replace notebook outputs from executed version.                                                                                                                                                   |
| `--output`, `-o`        | list[str] | no       |          | Value, figure, or table to save after a cell runs, e.g., 'kind=value,cell_id=3f9a1c2e,variable_name=k' or 'kind=figure,cell_id=8b77d0aa,variable_name=fig,output_path=figures/fit.pdf'. Can be repeated. |
| `--verbose`, `-v`       | boolean   | no       | False    | Print verbose output.                                                                                                                                                                                    |

<a id="subcommand-notebooks-nb-add-output"></a>

#### `calkit notebooks|nb add-output`

Save a value, figure, or table from a cell each time the pipeline runs the notebook.

Usage:

```text
calkit notebooks|nb add-output [OPTIONS] PATH KIND
```

Arguments:

| Argument | Type | Required | Default | Description                          |
| -------- | ---- | -------- | ------- | ------------------------------------ |
| `path`   | str  | yes      |         | Path to the notebook.                |
| `kind`   | str  | yes      |         | Kind: 'value', 'figure', or 'table'. |

Options:

| Option                  | Type      | Required | Default | Description                                                                                                           |
| ----------------------- | --------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------- |
| `--cell-id`             | str       | no       |         | ID of cell to save after.                                                                                             |
| `--cell-index`          | int       | no       |         | Index of cell to save after, starting at 0 (adds cell IDs if the notebook has none).                                  |
| `--variable-name`, `-v` | list[str] | no       |         | Variable to save (can be repeated for values). If not given, saves what the cell displays, e.g., a plot or df.head(). |
| `--output-path`, `-o`   | str       | no       |         | Figure or table path, e.g., figures/fit.pdf or tables/rates.tex.                                                      |
| `--format`              | str       | no       |         | Number format for tables, e.g., '.3f'.                                                                                |
| `--stage`               | str       | no       |         | Stage name, if several run the notebook.                                                                              |
| `--json`                | boolean   | no       | False   | Print the result as JSON.                                                                                             |

<a id="subcommand-notebooks-nb-remove-output"></a>

#### `calkit notebooks|nb remove-output`

Stop saving a value, figure, or table from a notebook's cell.

Usage:

```text
calkit notebooks|nb remove-output [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description           |
| -------- | ---- | -------- | ------- | --------------------- |
| `path`   | str  | yes      |         | Path to the notebook. |

Options:

| Option                  | Type | Required | Default | Description                              |
| ----------------------- | ---- | -------- | ------- | ---------------------------------------- |
| `--variable-name`, `-v` | str  | no       |         | Value to stop saving, by name.           |
| `--output-path`, `-o`   | str  | no       |         | Figure or table to stop saving.          |
| `--cell-id`             | str  | no       |         | Stop saving everything after this cell.  |
| `--stage`               | str  | no       |         | Stage name, if several run the notebook. |

<a id="subcommand-notebooks-nb-outputs"></a>

#### `calkit notebooks|nb outputs`

List values, figures, and tables saved from a notebook's cells, and how to cite each.

Usage:

```text
calkit notebooks|nb outputs [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description           |
| -------- | ---- | -------- | ------- | --------------------- |
| `path`   | str  | yes      |         | Path to the notebook. |

Options:

| Option   | Type    | Required | Default | Description         |
| -------- | ------- | -------- | ------- | ------------------- |
| `--json` | boolean | no       | False   | Print them as JSON. |

<a id="subcommand-notebooks-nb-export-marimo-wasm"></a>

#### `calkit notebooks|nb export-marimo-wasm`

Export a marimo notebook to a WebAssembly app.

Usage:

```text
calkit notebooks|nb export-marimo-wasm [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description    |
| -------- | ---- | -------- | ------- | -------------- |
| `path`   | str  | yes      |         | Notebook path. |

Options:

| Option                | Type      | Required | Default | Description                                                                                                             |
| --------------------- | --------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------- |
| `-o`, `--output`      | str       | yes      |         | Output path for the app.                                                                                                |
| `--environment`, `-e` | str       | no       |         | Name or path to the spec of the environment in which to export the notebook; must include marimo.                       |
| `--mode`              | str       | no       | run     | Whether the app is read-only ('run') or editable.                                                                       |
| `--show-code`         | boolean   | no       | False   | Show notebook code in the app.                                                                                          |
| `--layout`            | str       | no       |         | Path to the layout file named in the notebook's marimo.App(layout_file=...) call.                                       |
| `--include`           | list[str] | no       |         | Path to publish with the app, copied beneath 'public' at its project-relative path. May be a glob, and may be repeated. |
| `--no-validate`       | boolean   | no       | False   | Skip executing the notebook to check it works before exporting.                                                         |
| `--no-check`          | boolean   | no       | False   | Do not check environment before exporting.                                                                              |
| `--verbose`, `-v`     | boolean   | no       | False   | Print verbose output.                                                                                                   |

<a id="command-group-list-ls"></a>

### `calkit list|ls`

List Calkit objects.

| Command                                                         | Description                                                                                                                               |
| --------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| [`notebooks\|nb`](#subcommand-list-ls-notebooks-nb)             | List notebooks in the project.                                                                                                            |
| [`figures\|figs`](#subcommand-list-ls-figures-figs)             | List figures in the project.                                                                                                              |
| [`datasets`](#subcommand-list-ls-datasets)                      | List datasets in the project.                                                                                                             |
| [`results`](#subcommand-list-ls-results)                        | List results in the project.                                                                                                              |
| [`documents\|docs`](#subcommand-list-ls-documents-docs)         | List documents in the project, including publications and presentations, each with which it is, and those synced with, e.g., Google Docs. |
| [`presentations\|pres`](#subcommand-list-ls-presentations-pres) | List presentations in the project.                                                                                                        |
| [`tables\|tbls`](#subcommand-list-ls-tables-tbls)               | List tables in the project.                                                                                                               |
| [`questions\|q`](#subcommand-list-ls-questions-q)               | List the project's questions (1-indexed).                                                                                                 |
| [`comments`](#subcommand-list-ls-comments)                      | List review comment threads in LaTeX, Typst, Markdown, and Quarto documents.                                                              |
| [`publications\|pubs`](#subcommand-list-ls-publications-pubs)   | List publications in the project.                                                                                                         |
| [`misc`](#subcommand-list-ls-misc)                              | List misc artifacts in the project, i.e., attributed paths that aren't one of the typed kinds.                                            |
| [`references\|refs`](#subcommand-list-ls-references-refs)       | List reference collections in the project.                                                                                                |
| [`environments\|envs`](#subcommand-list-ls-environments-envs)   | List environments in the project.                                                                                                         |
| [`requirements\|reqs`](#subcommand-list-ls-requirements-reqs)   | List what a machine needs to run the project.                                                                                             |
| [`templates`](#subcommand-list-ls-templates)                    | List all available Calkit templates, grouped by kind.                                                                                     |
| [`installed`](#subcommand-list-ls-installed)                    | List apps installed on this machine that Calkit can install.                                                                              |
| [`installers`](#subcommand-list-ls-installers)                  | List apps with a registered native installer.                                                                                             |
| [`procedures`](#subcommand-list-ls-procedures)                  | List procedures in the current project.                                                                                                   |
| [`releases`](#subcommand-list-ls-releases)                      | List releases.                                                                                                                            |
| [`stages`](#subcommand-list-ls-stages)                          | List pipeline stages, including subprojects'.                                                                                             |
| [`subprojects`](#subcommand-list-ls-subprojects)                | List subprojects, including nested ones, by path.                                                                                         |
| [`latex-diffs`](#subcommand-list-ls-latex-diffs)                | List the LaTeX diffs the pipeline keeps and whether each is current.                                                                      |
| [`remotes`](#subcommand-list-ls-remotes)                        | List Git and DVC remotes.                                                                                                                 |
| [`imports`](#subcommand-list-ls-imports)                        | List everything in the project that was imported from elsewhere.                                                                          |
| [`kits`](#subcommand-list-ls-kits)                              | List the kits created from this project, newest first.                                                                                    |

<a id="subcommand-list-ls-notebooks-nb"></a>

#### `calkit list|ls notebooks|nb`

List notebooks in the project.

Usage:

```text
calkit list|ls notebooks|nb [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-figures-figs"></a>

#### `calkit list|ls figures|figs`

List figures in the project.

Usage:

```text
calkit list|ls figures|figs [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description                                                     |
| ----------------- | ------- | -------- | ------- | --------------------------------------------------------------- |
| `--json`          | boolean | no       | False   | Output result as JSON.                                          |
| `--declared-only` | boolean | no       | False   | Only list figures declared in calkit.yaml; skip auto-detection. |

<a id="subcommand-list-ls-datasets"></a>

#### `calkit list|ls datasets`

List datasets in the project.

Usage:

```text
calkit list|ls datasets [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description                                                      |
| ----------------- | ------- | -------- | ------- | ---------------------------------------------------------------- |
| `--json`          | boolean | no       | False   | Output result as JSON.                                           |
| `--declared-only` | boolean | no       | False   | Only list datasets declared in calkit.yaml; skip auto-detection. |

<a id="subcommand-list-ls-results"></a>

#### `calkit list|ls results`

List results in the project.

Shown with the stage that writes each one, which is what 'calkit run' would use to bring it up to date.

Usage:

```text
calkit list|ls results [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description                                                     |
| ----------------- | ------- | -------- | ------- | --------------------------------------------------------------- |
| `--json`          | boolean | no       | False   | Output result as JSON.                                          |
| `--declared-only` | boolean | no       | False   | Only list results declared in calkit.yaml; skip auto-detection. |
| `--status`, `-s`  | boolean | no       | False   | Also say whether each result's stage is up to date.             |

<a id="subcommand-list-ls-documents-docs"></a>

#### `calkit list|ls documents|docs`

List documents in the project, including publications and presentations, each with which it is, and those synced with, e.g., Google Docs.

Usage:

```text
calkit list|ls documents|docs [OPTIONS]
```

Options:

| Option           | Type    | Required | Default | Description                                           |
| ---------------- | ------- | -------- | ------- | ----------------------------------------------------- |
| `--status`, `-s` | boolean | no       | False   | Also say whether each document's stage is up to date. |
| `--json`         | boolean | no       | False   | Output result as JSON.                                |

<a id="subcommand-list-ls-presentations-pres"></a>

#### `calkit list|ls presentations|pres`

List presentations in the project.

Usage:

```text
calkit list|ls presentations|pres [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description                                                           |
| ----------------- | ------- | -------- | ------- | --------------------------------------------------------------------- |
| `--json`          | boolean | no       | False   | Output result as JSON.                                                |
| `--declared-only` | boolean | no       | False   | Only list presentations declared in calkit.yaml; skip auto-detection. |

<a id="subcommand-list-ls-tables-tbls"></a>

#### `calkit list|ls tables|tbls`

List tables in the project.

Tabular files are detected wherever they're kept, so a table that is also a dataset or a result is listed here too. Each is shown with the stage that writes it, if any, which is the one 'calkit run' would use to bring it up to date.

Usage:

```text
calkit list|ls tables|tbls [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description                                                    |
| ----------------- | ------- | -------- | ------- | -------------------------------------------------------------- |
| `--columns`       | boolean | no       | False   | Also read each table's column names from its header.           |
| `--status`, `-s`  | boolean | no       | False   | Also say whether each table's stage is up to date.             |
| `--json`          | boolean | no       | False   | Output result as JSON.                                         |
| `--declared-only` | boolean | no       | False   | Only list tables declared in calkit.yaml; skip auto-detection. |

<a id="subcommand-list-ls-questions-q"></a>

#### `calkit list|ls questions|q`

List the project's questions (1-indexed).

Each has a row of letters: H if it has a hypothesis, A if it's answered, then V if it's verified and V if it's validated, colored as in the hub, with a dash for each it doesn't have yet. Evidence isn't checked against the pipeline here; 'calkit check questions' does that. Subprojects' questions are listed too, numbered within each. Use 'calkit show question' to see one in full.

Usage:

```text
calkit list|ls questions|q [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-comments"></a>

#### `calkit list|ls comments`

List review comment threads in LaTeX, Typst, Markdown, and Quarto documents.

Usage:

```text
calkit list|ls comments [OPTIONS] [PATH]
```

Arguments:

| Argument | Type | Required | Default | Description                                                                                                                                                                     |
| -------- | ---- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `path`   | str  | no       |         | Document to list threads from, including files it inputs, or a PDF, to list its review file's comments. Defaults to every document the pipeline builds or calkit.yaml declares. |

Options:

| Option               | Type    | Required | Default | Description             |
| -------------------- | ------- | -------- | ------- | ----------------------- |
| `--unresolved`, `-u` | boolean | no       | False   | Only list open threads. |
| `--json`             | boolean | no       | False   | Output result as JSON.  |

<a id="subcommand-list-ls-publications-pubs"></a>

#### `calkit list|ls publications|pubs`

List publications in the project.

Usage:

```text
calkit list|ls publications|pubs [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-misc"></a>

#### `calkit list|ls misc`

List misc artifacts in the project, i.e., attributed paths that aren't one of the typed kinds.

Usage:

```text
calkit list|ls misc [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-references-refs"></a>

#### `calkit list|ls references|refs`

List reference collections in the project.

Usage:

```text
calkit list|ls references|refs [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-environments-envs"></a>

#### `calkit list|ls environments|envs`

List environments in the project.

Usage:

```text
calkit list|ls environments|envs [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-requirements-reqs"></a>

#### `calkit list|ls requirements|reqs`

List what a machine needs to run the project.

That's the project's requirements, then those of each environment and stage, each with where it was declared. Nothing is checked; use 'calkit check reqs' for that.

Usage:

```text
calkit list|ls requirements|reqs [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-templates"></a>

#### `calkit list|ls templates`

List all available Calkit templates, grouped by kind.

A template is named by its kind and name, except a project template, which names a project on a hub and so is `owner/project`.

Usage:

```text
calkit list|ls templates [OPTIONS]
```

Options:

| Option         | Type    | Required | Default | Description                      |
| -------------- | ------- | -------- | ------- | -------------------------------- |
| `--kind`, `-k` | str     | no       |         | Only show templates of one kind. |
| `--json`       | boolean | no       | False   | Output result as JSON.           |

<a id="subcommand-list-ls-installed"></a>

#### `calkit list|ls installed`

List apps installed on this machine that Calkit can install.

What's reported is whether the app is on this machine, not whether Calkit put it there, since an app installed another way satisfies a requirement just the same. `installed_by_calkit` says which ones Calkit installed, so this doubles as a record of what it changed here. The resolved path is reported rather than a yes, because which copy is found is usually the thing worth seeing, e.g., a system Julia ahead of the one a project's environment loads.

Usage:

```text
calkit list|ls installed [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description                         |
| -------- | ------- | -------- | ------- | ----------------------------------- |
| `--all`  | boolean | no       | False   | Include apps that aren't installed. |
| `--json` | boolean | no       | False   | Output result as JSON.              |

<a id="subcommand-list-ls-installers"></a>

#### `calkit list|ls installers`

List apps with a registered native installer.

These can be declared as `kind: app` dependencies in `calkit.yaml` and Calkit will offer to install them via `calkit install <name>` or automatically during `calkit run` on an interactive TTY.

Usage:

```text
calkit list|ls installers [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-procedures"></a>

#### `calkit list|ls procedures`

List procedures in the current project.

Usage:

```text
calkit list|ls procedures [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-releases"></a>

#### `calkit list|ls releases`

List releases.

Usage:

```text
calkit list|ls releases [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-stages"></a>

#### `calkit list|ls stages`

List pipeline stages, including subprojects'.

Usage:

```text
calkit list|ls stages [OPTIONS]
```

Options:

| Option         | Type      | Required | Default | Description             |
| -------------- | --------- | -------- | ------- | ----------------------- |
| `--kind`, `-k` | list[str] | no       |         | Filter stages by kind.  |
| `--stale`      | boolean   | no       | False   | Show only stale stages. |
| `--json`       | boolean   | no       | False   | Output result as JSON.  |

<a id="subcommand-list-ls-subprojects"></a>

#### `calkit list|ls subprojects`

List subprojects, including nested ones, by path.

Usage:

```text
calkit list|ls subprojects [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-latex-diffs"></a>

#### `calkit list|ls latex-diffs`

List the LaTeX diffs the pipeline keeps and whether each is current.

Usage:

```text
calkit list|ls latex-diffs [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-remotes"></a>

#### `calkit list|ls remotes`

List Git and DVC remotes.

Usage:

```text
calkit list|ls remotes [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-imports"></a>

#### `calkit list|ls imports`

List everything in the project that was imported from elsewhere.

Walks every artifact kind, so an import shows up here whichever list it was recorded in. Entries are annotated with the kind they came from and a one-line description of the source, since where a file came from is the question being asked and it's spelled differently for a Git repo, a project, a URL, and a DOI.

What each import resolved to -- the commit, the checksum, when it was fetched -- is read from '.calkit/imports.json' and shown under 'locked', so both halves of the record are in one listing.

Usage:

```text
calkit list|ls imports [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-list-ls-kits"></a>

#### `calkit list|ls kits`

List the kits created from this project, newest first.

Read from the tags 'calkit new kit' records, so fetch tags first, e.g., with 'git fetch --tags', to see those others created.

Usage:

```text
calkit list|ls kits [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description    |
| -------- | ------- | -------- | ------- | -------------- |
| `--json` | boolean | no       | False   | Print as JSON. |

<a id="command-group-show"></a>

### `calkit show`

Show Calkit objects.

| Command                                      | Description                                                           |
| -------------------------------------------- | --------------------------------------------------------------------- |
| [`question\|q`](#subcommand-show-question-q) | Show a question in full as Markdown, with its evidence and sign-offs. |
| [`latex-diff`](#subcommand-show-latex-diff)  | Open a LaTeX diff the pipeline keeps.                                 |
| [`table\|tbl`](#subcommand-show-table-tbl)   | Show a table, or part of one.                                         |
| [`result\|res`](#subcommand-show-result-res) | Show a result's keys and values.                                      |

<a id="subcommand-show-question-q"></a>

#### `calkit show question|q`

Show a question in full as Markdown, with its evidence and sign-offs.

Placeholders in the text, such as `{improvement:.1f}`, are filled from the question's value evidence, so numbers shown are read from the results files rather than retyped into `calkit.yaml`. The pipeline stages behind its evidence are shown too, upstream first.

Usage:

```text
calkit show question|q [OPTIONS] QUESTION
```

Arguments:

| Argument   | Type | Required | Default | Description                                                                                                                              |
| ---------- | ---- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| `question` | str  | yes      |         | The question's 1-based position, as 'calkit list questions' numbers it, or its name; prefix a subproject's with its path, e.g., 'sub:1'. |

Options:

| Option   | Type    | Required | Default | Description                                                                                    |
| -------- | ------- | -------- | ------- | ---------------------------------------------------------------------------------------------- |
| `--json` | boolean | no       | False   | Output result as JSON.                                                                         |
| `--raw`  | boolean | no       | False   | Show the text as written, with its {name} placeholders, instead of rendered from the evidence. |

<a id="subcommand-show-latex-diff"></a>

#### `calkit show latex-diff`

Open a LaTeX diff the pipeline keeps.

From VS Code's terminal it opens in the editor, otherwise in the system's PDF viewer.

Usage:

```text
calkit show latex-diff [OPTIONS] [TARGET]
```

Arguments:

| Argument | Type | Required | Default | Description                                                                                                                                                |
| -------- | ---- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `target` | str  | no       |         | Which diff: its stage or PDF, the document or its PDF, the latex stage, or the revision it compares against. Can be omitted if the project keeps only one. |

Options:

| Option  | Type    | Required | Default | Description                                      |
| ------- | ------- | -------- | ------- | ------------------------------------------------ |
| `--run` | boolean | no       | False   | Build the diff first if it's stale or not built. |

<a id="subcommand-show-table-tbl"></a>

#### `calkit show table|tbl`

Show a table, or part of one.

With --status, says whether the stage that writes the table has been run since its inputs last changed. At a --git-ref that's reconstructed from the dvc.lock committed there, since there is nothing on disk at an old commit for DVC to hash, and what it couldn't check is reported rather than assumed current.

Usage:

```text
calkit show table|tbl [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description        |
| -------- | ---- | -------- | ------- | ------------------ |
| `path`   | str  | yes      |         | Path to the table. |

Options:

| Option           | Type      | Required | Default | Description                                                                                                                                     |
| ---------------- | --------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| `--column`, `-c` | list[str] | no       |         | Only show these columns, in this order. Can be a glob, e.g., `*_mod`, and can be given more than once.                                          |
| `--filter`, `-f` | list[str] | no       |         | Only show rows matching COLUMN=VALUE, COLUMN~TEXT (contains, ignoring case), or COLUMN>NUMBER. Can be given more than once, and all must match. |
| `--rows`, `-r`   | str       | no       |         | Only show these rows, 1-based, e.g., '1-20', '5,9', '40-'.                                                                                      |
| `--head`, `-n`   | int range | no       |         | Only show the first N rows.                                                                                                                     |
| `--tail`         | int range | no       |         | Only show the last N rows.                                                                                                                      |
| `--git-ref`      | str       | no       |         | Show the table as of this Git branch, tag, or commit instead of the working tree.                                                               |
| `--status`, `-s` | boolean   | no       | False   | Also say whether the table is up to date.                                                                                                       |
| `--vscode`       | boolean   | no       | False   | Open the table in VS Code instead of printing it.                                                                                               |
| `--engine`       | str       | no       |         | Dataframe engine for formats the standard library can't read, e.g., Parquet. Defaults to the configured one.                                    |

<a id="subcommand-show-result-res"></a>

#### `calkit show result|res`

Show a result's keys and values.

Keys are shown dotted, the way a question's value evidence names them, so what's printed is what an answer can cite. With --status, says whether the stage that writes the result has been run since its inputs last changed.

Usage:

```text
calkit show result|res [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description         |
| -------- | ---- | -------- | ------- | ------------------- |
| `path`   | str  | yes      |         | Path to the result. |

Options:

| Option           | Type      | Required | Default | Description                                                                                                                     |
| ---------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `--key`, `-k`    | list[str] | no       |         | Only show these keys, dotted as a question's evidence writes them, e.g., `steady_state.saved_pct`. Can be given more than once. |
| `--depth`, `-d`  | int       | no       |         | Stop flattening this many levels in and show the rest of each value as JSON.                                                    |
| `--git-ref`      | str       | no       |         | Show the result as of this Git branch, tag, or commit instead of the working tree.                                              |
| `--status`, `-s` | boolean   | no       | False   | Also say whether the result is up to date.                                                                                      |
| `--vscode`       | boolean   | no       | False   | Open the result in VS Code instead of printing it.                                                                              |
| `--json`         | boolean   | no       | False   | Output result as JSON.                                                                                                          |

<a id="command-group-describe-desc"></a>

### `calkit describe|desc`

Describe things.

| Command                                                             | Description                                                        |
| ------------------------------------------------------------------- | ------------------------------------------------------------------ |
| [`system`](#subcommand-describe-desc-system)                        | Describe the system.                                               |
| [`environment\|env`](#subcommand-describe-desc-environment-env)     | Describe a single environment, including spec and lock file paths. |
| [`environments\|envs`](#subcommand-describe-desc-environments-envs) | Describe all environments, including spec and lock file paths.     |
| [`subprojects`](#subcommand-describe-desc-subprojects)              | Describe subprojects, including nested ones.                       |
| [`storage`](#subcommand-describe-desc-storage)                      | Describe project's Git and DVC storage.                            |
| [`schema`](#subcommand-describe-desc-schema)                        | Print the JSON schema for calkit.yaml.                             |
| [`connections`](#subcommand-describe-desc-connections)              | Describe components and connections between them.                  |
| [`file`](#subcommand-describe-desc-file)                            | Describe a file, what made it, and whether it's reproducible.      |

<a id="subcommand-describe-desc-system"></a>

#### `calkit describe|desc system`

Describe the system.

Usage:

```text
calkit describe|desc system [OPTIONS]
```

Options:

| Option   | Type      | Required | Default | Description                                                                        |
| -------- | --------- | -------- | ------- | ---------------------------------------------------------------------------------- |
| `--json` | boolean   | no       | False   | Output result as JSON.                                                             |
| `--app`  | list[str] | no       |         | An app whose version to include, beyond the ones always reported. Repeat for more. |

<a id="subcommand-describe-desc-environment-env"></a>

#### `calkit describe|desc environment|env`

Describe a single environment, including spec and lock file paths.

Usage:

```text
calkit describe|desc environment|env [OPTIONS]
```

Options:

| Option         | Type    | Required | Default | Description            |
| -------------- | ------- | -------- | ------- | ---------------------- |
| `--name`, `-n` | str     | yes      |         | Environment name.      |
| `--json`       | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-describe-desc-environments-envs"></a>

#### `calkit describe|desc environments|envs`

Describe all environments, including spec and lock file paths.

Usage:

```text
calkit describe|desc environments|envs [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-describe-desc-subprojects"></a>

#### `calkit describe|desc subprojects`

Describe subprojects, including nested ones.

Stages and environments are named as in the subproject itself; from here, they're addressed as '<path>:<name>'.

Usage:

```text
calkit describe|desc subprojects [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-describe-desc-storage"></a>

#### `calkit describe|desc storage`

Describe project's Git and DVC storage.

Git storage is the project's Git remote, e.g., on GitHub, and DVC storage is set in the project's settings on the hub.

Usage:

```text
calkit describe|desc storage [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description            |
| -------- | ------- | -------- | ------- | ---------------------- |
| `--json` | boolean | no       | False   | Output result as JSON. |

<a id="subcommand-describe-desc-schema"></a>

#### `calkit describe|desc schema`

Print the JSON schema for calkit.yaml.

Editors can use this to validate and autocomplete the file. See https://docs.calkit.org/calkit-yaml for how to set that up.

Usage:

```text
calkit describe|desc schema [OPTIONS]
```

Options:

| Option           | Type    | Required | Default | Description                                               |
| ---------------- | ------- | -------- | ------- | --------------------------------------------------------- |
| `--output`, `-o` | str     | no       |         | Path at which to write the schema instead of printing it. |
| `--kit`          | boolean | no       | False   | Print the schema for kit manifests instead.               |

<a id="subcommand-describe-desc-connections"></a>

#### `calkit describe|desc connections`

Describe components and connections between them.

Lists scripts, notebooks, and documents in pipeline, what each makes and uses, and what's shown with no origin defined.

Usage:

```text
calkit describe|desc connections [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description    |
| -------- | ------- | -------- | ------- | -------------- |
| `--json` | boolean | no       | False   | Print as JSON. |

<a id="subcommand-describe-desc-file"></a>

#### `calkit describe|desc file`

Describe a file, what made it, and whether it's reproducible.

Says what kind of artifact it is, which stage makes it, whether that's up to date, and which inputs have no recorded origin. Reads the kit embedded in it, if it has one, so this works for a file shared from another project; otherwise, describes it as part of this project.

Usage:

```text
calkit describe|desc file [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description     |
| -------- | ---- | -------- | ------- | --------------- |
| `path`   | str  | yes      |         | Path of a file. |

Options:

| Option   | Type    | Required | Default | Description    |
| -------- | ------- | -------- | ------- | -------------- |
| `--json` | boolean | no       | False   | Print as JSON. |

<a id="command-group-import"></a>

### `calkit import`

Import objects.

| Command                                                 | Description                                                                                               |
| ------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| [`dataset`](#subcommand-import-dataset)                 | Import a dataset.                                                                                         |
| [`path`](#subcommand-import-path)                       | Import a file from elsewhere, recording where it came from.                                               |
| [`figure`](#subcommand-import-figure)                   | Import a figure from elsewhere, e.g., another Calkit project.                                             |
| [`environment`](#subcommand-import-environment)         | Import an environment from another project.                                                               |
| [`zenodo`](#subcommand-import-zenodo)                   | Import files from a Zenodo record.                                                                        |
| [`google-slides`](#subcommand-import-google-slides)     | Add a Google Slides presentation to the project, with a stage that exports it, its PDFs as presentations. |
| [`google-drawings`](#subcommand-import-google-drawings) | Add a Google Drawings drawing to the project, with a stage that exports it, its exports as figures.       |
| [`google-docs`](#subcommand-import-google-docs)         | Add a Google Docs document to the project, with a stage that exports it.                                  |
| [`google-sheets`](#subcommand-import-google-sheets)     | Add a Google Sheets spreadsheet to the project, with a stage that exports it.                             |

<a id="subcommand-import-dataset"></a>

#### `calkit import dataset`

Import a dataset.

Currently only supports datasets kept in DVC, not Git.

Usage:

```text
calkit import dataset [OPTIONS] SRC-PATH [DEST-PATH]
```

Arguments:

| Argument    | Type | Required | Default | Description                                                                                          |
| ----------- | ---- | -------- | ------- | ---------------------------------------------------------------------------------------------------- |
| `src_path`  | str  | yes      |         | Location of dataset, including project owner and name, e.g., someone/some-project/data/some-data.csv |
| `dest_path` | str  | no       |         | Output path at which to save.                                                                        |

Options:

| Option              | Type      | Required | Default | Description                                                                     |
| ------------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------- |
| `--filter-paths`    | list[str] | no       |         | Filter paths in target dataset if it's a folder.                                |
| `--no-commit`       | boolean   | no       | False   | Do not commit changes to repo.                                                  |
| `--no-dvc-pull`     | boolean   | no       | False   | Do not pull imported dataset with DVC.                                          |
| `--overwrite`, `-f` | boolean   | no       | False   | Force adding the dataset even if it already exists.                             |
| `--http`            | boolean   | no       | False   | Use the legacy HTTP URL for the imported project's DVC remote instead of ck://. |

<a id="subcommand-import-path"></a>

#### `calkit import path`

Import a file from elsewhere, recording where it came from.

For a script or config maintained outside this project, e.g., a site setup script shared between projects. The copy is committed here, so the project stays self-contained and the pipeline can depend on it; the entry records the source so it can be refreshed with 'calkit sync import' and so the file isn't one whose origin nobody knows.

Usage:

```text
calkit import path [OPTIONS] SRC-PATH [DEST-PATH]
```

Arguments:

| Argument    | Type | Required | Default | Description                                                                                                                                                                                                                                                                                                                                           |
| ----------- | ---- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `src_path`  | str  | yes      |         | Where to get the file: a URL, including a GitHub or GitLab link to a file or a link to a file on the Calkit hub, e.g., calkit.io/someone/some-project/figures/plot.png, an SSH clone URL like git@github.com:owner/repo/path, a DOI, a Calkit project path like someone/some-project/scripts/setup.sh, or a path inside the repo named by --git-repo. |
| `dest_path` | str  | no       |         | Path at which to save it in this project. Defaults to the path within the source project for a Calkit project source, and to the file's name for a Git repo, a URL, or anything else that has no project-relative path.                                                                                                                               |

Options:

| Option              | Type    | Required | Default | Description                                                                                                                                                                                                                                                                                        |
| ------------------- | ------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--kind`            | str     | no       | misc    | What kind of artifact this is: 'dataset', 'figure', 'publication', or 'misc' (default), which is where a path that isn't one of the typed artifacts belongs.                                                                                                                                       |
| `--git-repo`        | str     | no       |         | Clone URL of a Git repo to take the file from, for a repo that isn't a Calkit project.                                                                                                                                                                                                             |
| `--git-ref`         | str     | no       |         | Branch, tag, or commit to follow, recorded so 'calkit sync import' knows where to look next time, and overriding one read out of the URL. Needed for a URL whose branch name contains a slash. Defaults to the default branch. Either way, the commit fetched is recorded in .calkit/imports.json. |
| `--title`           | str     | no       |         | Title for the entry. Defaults to the source project's, for a Calkit project source.                                                                                                                                                                                                                |
| `--description`     | str     | no       |         | Description for the entry. Defaults to the source project's, for a Calkit project source.                                                                                                                                                                                                          |
| `--overwrite`, `-f` | boolean | no       | False   | Replace an existing file or entry at this path.                                                                                                                                                                                                                                                    |
| `--no-commit`       | boolean | no       | False   | Do not commit changes to repo.                                                                                                                                                                                                                                                                     |

<a id="subcommand-import-figure"></a>

#### `calkit import figure`

Import a figure from elsewhere, e.g., another Calkit project.

The same as 'calkit import path --kind figure'.

Usage:

```text
calkit import figure [OPTIONS] SRC-PATH [DEST-PATH]
```

Arguments:

| Argument    | Type | Required | Default | Description                                                                                                                                                                                                                                                                                                                                           |
| ----------- | ---- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `src_path`  | str  | yes      |         | Where to get the file: a URL, including a GitHub or GitLab link to a file or a link to a file on the Calkit hub, e.g., calkit.io/someone/some-project/figures/plot.png, an SSH clone URL like git@github.com:owner/repo/path, a DOI, a Calkit project path like someone/some-project/scripts/setup.sh, or a path inside the repo named by --git-repo. |
| `dest_path` | str  | no       |         | Path at which to save it in this project. Defaults to the path within the source project for a Calkit project source, and to the file's name for a Git repo, a URL, or anything else that has no project-relative path.                                                                                                                               |

Options:

| Option              | Type    | Required | Default | Description                                                                                                                                                                                                                                                                                        |
| ------------------- | ------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--git-repo`        | str     | no       |         | Clone URL of a Git repo to take the file from, for a repo that isn't a Calkit project.                                                                                                                                                                                                             |
| `--git-ref`         | str     | no       |         | Branch, tag, or commit to follow, recorded so 'calkit sync import' knows where to look next time, and overriding one read out of the URL. Needed for a URL whose branch name contains a slash. Defaults to the default branch. Either way, the commit fetched is recorded in .calkit/imports.json. |
| `--title`           | str     | no       |         | Title for the entry. Defaults to the source project's, for a Calkit project source.                                                                                                                                                                                                                |
| `--description`     | str     | no       |         | Description for the entry. Defaults to the source project's, for a Calkit project source.                                                                                                                                                                                                          |
| `--overwrite`, `-f` | boolean | no       | False   | Replace an existing file or entry at this path.                                                                                                                                                                                                                                                    |
| `--no-commit`       | boolean | no       | False   | Do not commit changes to repo.                                                                                                                                                                                                                                                                     |

<a id="subcommand-import-environment"></a>

#### `calkit import environment`

Import an environment from another project.

Usage:

```text
calkit import environment [OPTIONS] SRC
```

Arguments:

| Argument | Type | Required | Default | Description                                                                                                         |
| -------- | ---- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------- |
| `src`    | str  | yes      |         | Environment location and name, e.g., someone/some-project:env-name. If not present, the Calkit API will be queried. |

Options:

| Option              | Type    | Required | Default | Description                                         |
| ------------------- | ------- | -------- | ------- | --------------------------------------------------- |
| `--path`            | str     | no       |         | Output path at which to save.                       |
| `--name`, `-n`      | str     | no       |         | Name to use in the destination project.             |
| `--overwrite`, `-f` | boolean | no       | False   | Force adding the dataset even if it already exists. |
| `--no-commit`       | boolean | no       | False   | Do not commit changes.                              |

<a id="subcommand-import-zenodo"></a>

#### `calkit import zenodo`

Import files from a Zenodo record.

Usage:

```text
calkit import zenodo [OPTIONS] SRC DEST-DIR
```

Arguments:

| Argument   | Type | Required | Default | Description                                             |
| ---------- | ---- | -------- | ------- | ------------------------------------------------------- |
| `src`      | str  | yes      |         | Source URL or DOI.                                      |
| `dest_dir` | str  | yes      |         | Destination folder. Will be created if it doesn't exist |

Options:

| Option            | Type      | Required | Default | Description                                                                          |
| ----------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------ |
| `--kind`, `-k`    | str       | no       |         | What kind of artifact is being imported, e.g., a figure, dataset, publication.       |
| `--name-like`     | list[str] | no       |         | Filter for file names like this. Glob patterns accepted.                             |
| `--name-not-like` | list[str] | no       |         | Exclude names matching pattern.                                                      |
| `--storage`       | str       | no       |         | Storage backend to use (Git or DVC). If not specified, will be chosen based on size. |
| `--no-commit`     | boolean   | no       | False   | Do not commit changes to project.                                                    |

<a id="subcommand-import-google-slides"></a>

#### `calkit import google-slides`

Add a Google Slides presentation to the project, with a stage that exports it, its PDFs as presentations.

Usage:

```text
calkit import google-slides [OPTIONS] URL
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `url`    | str  | yes      |         | Its URL.    |

Options:

| Option           | Type      | Required | Default | Description                                                                           |
| ---------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------- |
| `--output`, `-o` | list[str] | yes      |         | File to export it to, by extension, e.g., 'figures/setup.png' or 'poster/poster.pdf'. |
| `--stage`        | str       | no       |         | Name of the stage that exports it. Defaults to 'export-' and the first output's name. |
| `--figure`       | list[str] | no       |         | Project figure to put in it, a PNG, JPEG, or GIF.                                     |
| `--kind`         | str       | no       |         | Kind of presentation, either 'slides' or 'poster'.                                    |
| `--no-commit`    | boolean   | no       | False   |                                                                                       |
| `--no-run`       | boolean   | no       | False   | Don't export it yet.                                                                  |

<a id="subcommand-import-google-drawings"></a>

#### `calkit import google-drawings`

Add a Google Drawings drawing to the project, with a stage that exports it, its exports as figures.

Usage:

```text
calkit import google-drawings [OPTIONS] URL
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `url`    | str  | yes      |         | Its URL.    |

Options:

| Option           | Type      | Required | Default | Description                                                                           |
| ---------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------- |
| `--output`, `-o` | list[str] | yes      |         | File to export it to, by extension, e.g., 'figures/setup.png' or 'poster/poster.pdf'. |
| `--stage`        | str       | no       |         | Name of the stage that exports it. Defaults to 'export-' and the first output's name. |
| `--no-commit`    | boolean   | no       | False   |                                                                                       |
| `--no-run`       | boolean   | no       | False   | Don't export it yet.                                                                  |

<a id="subcommand-import-google-docs"></a>

#### `calkit import google-docs`

Add a Google Docs document to the project, with a stage that exports it.

Usage:

```text
calkit import google-docs [OPTIONS] URL
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `url`    | str  | yes      |         | Its URL.    |

Options:

| Option           | Type      | Required | Default | Description                                                                           |
| ---------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------- |
| `--output`, `-o` | list[str] | yes      |         | File to export it to, by extension, e.g., 'figures/setup.png' or 'poster/poster.pdf'. |
| `--stage`        | str       | no       |         | Name of the stage that exports it. Defaults to 'export-' and the first output's name. |
| `--no-commit`    | boolean   | no       | False   |                                                                                       |
| `--no-run`       | boolean   | no       | False   | Don't export it yet.                                                                  |
| `--no-comments`  | boolean   | no       | False   | Leave its comments out of Markdown.                                                   |

<a id="subcommand-import-google-sheets"></a>

#### `calkit import google-sheets`

Add a Google Sheets spreadsheet to the project, with a stage that exports it.

Usage:

```text
calkit import google-sheets [OPTIONS] URL
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `url`    | str  | yes      |         | Its URL.    |

Options:

| Option           | Type      | Required | Default | Description                                                                           |
| ---------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------- |
| `--output`, `-o` | list[str] | yes      |         | File to export it to, by extension, e.g., 'figures/setup.png' or 'poster/poster.pdf'. |
| `--stage`        | str       | no       |         | Name of the stage that exports it. Defaults to 'export-' and the first output's name. |
| `--no-commit`    | boolean   | no       | False   |                                                                                       |
| `--no-run`       | boolean   | no       | False   | Don't export it yet.                                                                  |

<a id="command-group-office"></a>

### `calkit office`

Work with Microsoft Office.

| Command                                                           | Description                                                                                                                                                          |
| ----------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [`excel-chart-to-image`](#subcommand-office-excel-chart-to-image) | Extract a chart from Excel and save to image.                                                                                                                        |
| [`word-to-pdf`](#subcommand-office-word-to-pdf)                   | Convert a Word document to PDF.                                                                                                                                      |
| [`update-pptx-figures`](#subcommand-office-update-pptx-figures)   | Put figures in place of pictures in a PowerPoint file.                                                                                                               |
| [`update-pptx`](#subcommand-office-update-pptx)                   | Put the figures, values, and tables a PowerPoint file's shapes are linked to in them, e.g., a picture whose alt text title is 'calkit:figures/plot.png?kind=figure'. |

<a id="subcommand-office-excel-chart-to-image"></a>

#### `calkit office excel-chart-to-image`

Extract a chart from Excel and save to image.

Usage:

```text
calkit office excel-chart-to-image [OPTIONS] INPUT-FPATH OUTPUT-FPATH
```

Arguments:

| Argument       | Type | Required | Default | Description             |
| -------------- | ---- | -------- | ------- | ----------------------- |
| `input_fpath`  | str  | yes      |         | Input Excel file path.  |
| `output_fpath` | str  | yes      |         | Output image file path. |

Options:

| Option          | Type | Required | Default | Description        |
| --------------- | ---- | -------- | ------- | ------------------ |
| `--sheet`       | int  | no       | 1       | Sheet in workbook. |
| `--chart-index` | int  | no       | 0       | Chart index.       |

<a id="subcommand-office-word-to-pdf"></a>

#### `calkit office word-to-pdf`

Convert a Word document to PDF.

Usage:

```text
calkit office word-to-pdf [OPTIONS] INPUT-FPATH
```

Arguments:

| Argument      | Type | Required | Default | Description                    |
| ------------- | ---- | -------- | ------- | ------------------------------ |
| `input_fpath` | str  | yes      |         | Input Word document file path. |

Options:

| Option           | Type | Required | Default | Description                                                                          |
| ---------------- | ---- | -------- | ------- | ------------------------------------------------------------------------------------ |
| `-o`, `--output` | str  | no       |         | Output file path. If not specified, will be the same as input with a .pdf extension. |

<a id="subcommand-office-update-pptx-figures"></a>

#### `calkit office update-pptx-figures`

Put figures in place of pictures in a PowerPoint file.

Usage:

```text
calkit office update-pptx-figures [OPTIONS] SOURCE
```

Arguments:

| Argument | Type | Required | Default | Description                |
| -------- | ---- | -------- | ------- | -------------------------- |
| `source` | str  | yes      |         | PowerPoint file to update. |

Options:

| Option           | Type      | Required | Default | Description                                                                                                                                   |
| ---------------- | --------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `--figure`, `-f` | list[str] | yes      |         | Slide, picture name in the selection pane, and figure, e.g., '3:Plot=figures/plot.png', or '3=figures/plot.png' for the slide's only picture. |
| `--output`, `-o` | str       | no       |         | File to write (default: update in place).                                                                                                     |
| `--dpi`          | int       | no       | 300     | Resolution of a PDF figure.                                                                                                                   |

<a id="subcommand-office-update-pptx"></a>

#### `calkit office update-pptx`

Put the figures, values, and tables a PowerPoint file's shapes are linked to in them, e.g., a picture whose alt text title is 'calkit:figures/plot.png?kind=figure'.

Usage:

```text
calkit office update-pptx [OPTIONS] SOURCE
```

Arguments:

| Argument | Type | Required | Default | Description                |
| -------- | ---- | -------- | ------- | -------------------------- |
| `source` | str  | yes      |         | PowerPoint file to update. |

Options:

| Option           | Type    | Required | Default | Description                                                                                                             |
| ---------------- | ------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------- |
| `--output`, `-o` | str     | no       |         | File to write (default: update in place).                                                                               |
| `--project-dir`  | str     | no       |         | Project the linked files are in (default: current one, or, outside of one, the file's own, on this machine or its hub). |
| `--dpi`          | int     | no       | 300     | Resolution of a PDF figure.                                                                                             |
| `--relink`       | boolean | no       | False   | Link a file from another project to this one instead.                                                                   |

<a id="command-group-open"></a>

### `calkit open`

Open things.

| Command                               | Description                                                  |
| ------------------------------------- | ------------------------------------------------------------ |
| [`project`](#subcommand-open-project) | Open a project on this machine in its editor, from anywhere. |
| [`kit`](#subcommand-open-kit)         | Open the project in a file's calkit.                         |

<a id="subcommand-open-project"></a>

#### `calkit open project`

Open a project on this machine in its editor, from anywhere.

Looks for it among the Calkit projects in your home folder, e.g., in ~/calkit or ~/dev, or wherever Calkit created or cloned it, and offers to clone it into ~/calkit if it isn't there. The editor is the 'default_editor' setting, VS Code unless set otherwise, e.g., with 'calkit config set default_editor cursor', or the one given with '--with'. Editors built on VS Code, e.g., Cursor, VSCodium, Positron, or Antigravity, get Calkit's extension if they don't have it.

Usage:

```text
calkit open project [OPTIONS] PROJECT
```

Arguments:

| Argument  | Type | Required | Default | Description                                                                                                                               |
| --------- | ---- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `project` | str  | yes      |         | Project name, or owner and name, e.g., 'someone/my-proj', with its hub to clone from another, e.g., 'calkit.example.edu/someone/my-proj'. |

Options:

| Option         | Type    | Required | Default | Description                                                                                                                         |
| -------------- | ------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `--path`, `-p` | str     | no       |         | File in the project to open too, e.g., a notebook; a folder opens the project alone.                                                |
| `--yes`, `-y`  | boolean | no       | False   | Clone into ~/calkit without asking if it isn't here.                                                                                |
| `--with`, `-w` | str     | no       |         | Editor to open it with instead of the default, e.g., 'jupyterlab', or a command that takes the folder.                              |
| `--checkout`   | str     | no       |         | Checkout to open, e.g., one of its Git worktrees, rather than finding one.                                                          |
| `--hub`        | str     | no       |         | Hub to clone it from if it isn't here, e.g., https://calkit.example.edu, or localhost for a development hub. Defaults to calkit.io. |

<a id="subcommand-open-kit"></a>

#### `calkit open kit`

Open the project in a file's calkit.

Unpacks the kit into a project in the folder given, unless that's been done already, and opens it in the default editor. A kit has no Git history, so with '--clone', opens the project it came from instead, finding it on this machine or cloning it from its hub or Git remote, and says what's changed there since, e.g., whether the file has been remade. With '--hub', opens that project on the hub at the commit the kit came from.

Usage:

```text
calkit open kit [OPTIONS] PATH [DEST-DIR]
```

Arguments:

| Argument   | Type | Required | Default | Description                                                                                                |
| ---------- | ---- | -------- | ------- | ---------------------------------------------------------------------------------------------------------- |
| `path`     | str  | yes      |         | Path of a file with a calkit.                                                                              |
| `dest_dir` | str  | no       |         | Directory to unpack it into, or where it was unpacked before; needed unless opening with --clone or --hub. |

Options:

| Option          | Type    | Required | Default | Description                                                                                                                                         |
| --------------- | ------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--hub`         | boolean | no       | False   | Open its project on the hub, at the commit it came from.                                                                                            |
| `--clone`       | boolean | no       | False   | Open the project it came from, with its history, instead: the copy on this machine, or one cloned into ~/calkit, saying what's changed there since. |
| `--yes`, `-y`   | boolean | no       | False   | With --clone, clone it without asking if it isn't here.                                                                                             |
| `--unpack-only` | boolean | no       | False   | Unpack it without opening an editor, e.g., for scripts.                                                                                             |
| `--with`, `-w`  | str     | no       |         | Editor to open it with instead of the default.                                                                                                      |

<a id="command-group-browser-link"></a>

### `calkit browser-link`

Link the browser extension to Calkit on this machine.

| Command                                           | Description                                                           |
| ------------------------------------------------- | --------------------------------------------------------------------- |
| [`install`](#subcommand-browser-link-install)     | Let the browser extension work with projects on this machine.         |
| [`uninstall`](#subcommand-browser-link-uninstall) | Stop the browser extension working with projects on this machine.     |
| [`status`](#subcommand-browser-link-status)       | Check whether the browser extension can reach Calkit on this machine. |

<a id="subcommand-browser-link-install"></a>

#### `calkit browser-link install`

Let the browser extension work with projects on this machine.

Usage:

```text
calkit browser-link install [OPTIONS]
```

Options:

| Option           | Type      | Required | Default | Description                                                                         |
| ---------------- | --------- | -------- | ------- | ----------------------------------------------------------------------------------- |
| `--extension-id` | list[str] | no       |         | ID of another extension that may connect, e.g., one loaded unpacked in development. |

<a id="subcommand-browser-link-uninstall"></a>

#### `calkit browser-link uninstall`

Stop the browser extension working with projects on this machine.

Usage:

```text
calkit browser-link uninstall
```

<a id="subcommand-browser-link-status"></a>

#### `calkit browser-link status`

Check whether the browser extension can reach Calkit on this machine.

Usage:

```text
calkit browser-link status [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description    |
| -------- | ------- | -------- | ------- | -------------- |
| `--json` | boolean | no       | False   | Print as JSON. |

<a id="command-group-export"></a>

### `calkit export`

Export data and artifacts from various applications.

| Command                                                 | Description                                                                                                                     |
| ------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| [`mermaid`](#subcommand-export-mermaid)                 | Draw a Mermaid diagram, e.g., as a PDF, in an npm or Bun environment with the Mermaid CLI.                                      |
| [`inkscape`](#subcommand-export-inkscape)               | Export a figure from an SVG.                                                                                                    |
| [`gimp`](#subcommand-export-gimp)                       | Export a flattened figure from an XCF file.                                                                                     |
| [`pptx`](#subcommand-export-pptx)                       | Export slides from a PowerPoint file to PDF or PNG, with the figures, values, and tables its shapes are linked to put in first. |
| [`google-slides`](#subcommand-export-google-slides)     | Export a Google Slides presentation, putting figures, values, and tables in it first, and exporting figures from its slides.    |
| [`google-drawings`](#subcommand-export-google-drawings) | Export a Google Drawings drawing.                                                                                               |
| [`google-docs`](#subcommand-export-google-docs)         | Export a Google Docs document.                                                                                                  |
| [`google-sheets`](#subcommand-export-google-sheets)     | Export a Google Sheets spreadsheet.                                                                                             |

<a id="subcommand-export-mermaid"></a>

#### `calkit export mermaid`

Draw a Mermaid diagram, e.g., as a PDF, in an npm or Bun environment with the Mermaid CLI.

Usage:

```text
calkit export mermaid [OPTIONS] SOURCE
```

Arguments:

| Argument | Type | Required | Default | Description           |
| -------- | ---- | -------- | ------- | --------------------- |
| `source` | str  | yes      |         | Mermaid file to draw. |

Options:

| Option           | Type | Required | Default | Description                                  |
| ---------------- | ---- | -------- | ------- | -------------------------------------------- |
| `--output`, `-o` | str  | yes      |         | File to draw to: a PDF, SVG, or PNG.         |
| `--env`, `-e`    | str  | yes      |         | npm or Bun environment with the Mermaid CLI. |
| `--config`, `-c` | str  | no       |         | Mermaid configuration JSON.                  |

<a id="subcommand-export-inkscape"></a>

#### `calkit export inkscape`

Export a figure from an SVG.

Usage:

```text
calkit export inkscape [OPTIONS] SOURCE
```

Arguments:

| Argument | Type | Required | Default | Description         |
| -------- | ---- | -------- | ------- | ------------------- |
| `source` | str  | yes      |         | SVG to export from. |

Options:

| Option           | Type | Required | Default | Description                                          |
| ---------------- | ---- | -------- | ------- | ---------------------------------------------------- |
| `--output`, `-o` | str  | yes      |         | File to export to, e.g., a PNG or PDF.               |
| `--dpi`          | int  | no       |         | Resolution of a PNG.                                 |
| `--env`, `-e`    | str  | no       |         | Environment to run Inkscape in (default the system). |

<a id="subcommand-export-gimp"></a>

#### `calkit export gimp`

Export a flattened figure from an XCF file.

Usage:

```text
calkit export gimp [OPTIONS] SOURCE
```

Arguments:

| Argument | Type | Required | Default | Description              |
| -------- | ---- | -------- | ------- | ------------------------ |
| `source` | str  | yes      |         | XCF file to export from. |

Options:

| Option           | Type | Required | Default | Description                                      |
| ---------------- | ---- | -------- | ------- | ------------------------------------------------ |
| `--output`, `-o` | str  | yes      |         | File to export to, e.g., a PNG or TIFF.          |
| `--env`, `-e`    | str  | no       |         | Environment to run GIMP in (default the system). |

<a id="subcommand-export-pptx"></a>

#### `calkit export pptx`

Export slides from a PowerPoint file to PDF or PNG, with the figures, values, and tables its shapes are linked to put in first.

Usage:

```text
calkit export pptx [OPTIONS] SOURCE
```

Arguments:

| Argument | Type | Required | Default | Description                     |
| -------- | ---- | -------- | ------- | ------------------------------- |
| `source` | str  | yes      |         | PowerPoint file to export from. |

Options:

| Option                | Type      | Required | Default | Description                                                                                                                          |
| --------------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `--output`, `-o`      | list[str] | yes      |         | File to export to, after the slides it shows, e.g., '3=figures/setup.png' or '2,4-6=talk.pdf'; a PDF without them shows every slide. |
| `--dpi`               | int       | no       |         | Resolution of a PNG (default 300).                                                                                                   |
| `--trim`, `--no-trim` | boolean   | no       |         | Crop to what's drawn on each slide (default unless a PDF shows several or the whole deck).                                           |
| `--env`, `-e`         | str       | no       |         | Environment whose app exports them (default the system).                                                                             |
| `--project-dir`       | str       | no       | .       | Project the figures, values, and tables shown come from.                                                                             |

<a id="subcommand-export-google-slides"></a>

#### `calkit export google-slides`

Export a Google Slides presentation, putting figures, values, and tables in it first, and exporting figures from its slides.

Usage:

```text
calkit export google-slides [OPTIONS] URL
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `url`    | str  | yes      |         | Its URL.    |

Options:

| Option              | Type      | Required | Default | Description                                                                                                                            |
| ------------------- | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `--output`, `-o`    | list[str] | no       |         | File to export to, by extension, e.g., a .pdf, .png, or .csv.                                                                          |
| `--figure`          | list[str] | no       |         | Project figure to put in first, replacing the images tagged with its path, or added to the first slide.                                |
| `--slide`           | list[str] | no       |         | Figure to export from a slide, as its path and the slide's ID, e.g., 'figures/setup.pdf=g2c3a1b9_0_12', cropped to what's drawn on it. |
| `--input`           | list[str] | no       |         | Other input of the stage, e.g., a results file, whose values and tables the presentation may show.                                     |
| `--edit-time-path`  | str       | no       |         | Where to record when it was last edited.                                                                                               |
| `--components-path` | str       | no       |         | Where to record the figures, values, and tables it shows.                                                                              |

<a id="subcommand-export-google-drawings"></a>

#### `calkit export google-drawings`

Export a Google Drawings drawing.

Usage:

```text
calkit export google-drawings [OPTIONS] URL
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `url`    | str  | yes      |         | Its URL.    |

Options:

| Option             | Type      | Required | Default | Description                                                   |
| ------------------ | --------- | -------- | ------- | ------------------------------------------------------------- |
| `--output`, `-o`   | list[str] | no       |         | File to export to, by extension, e.g., a .pdf, .png, or .csv. |
| `--edit-time-path` | str       | no       |         | Where to record when it was last edited.                      |

<a id="subcommand-export-google-docs"></a>

#### `calkit export google-docs`

Export a Google Docs document.

Usage:

```text
calkit export google-docs [OPTIONS] URL
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `url`    | str  | yes      |         | Its URL.    |

Options:

| Option             | Type      | Required | Default | Description                                                   |
| ------------------ | --------- | -------- | ------- | ------------------------------------------------------------- |
| `--output`, `-o`   | list[str] | no       |         | File to export to, by extension, e.g., a .pdf, .png, or .csv. |
| `--edit-time-path` | str       | no       |         | Where to record when it was last edited.                      |
| `--comments`       | boolean   | no       | False   | Keep its comments in Markdown.                                |

<a id="subcommand-export-google-sheets"></a>

#### `calkit export google-sheets`

Export a Google Sheets spreadsheet.

Usage:

```text
calkit export google-sheets [OPTIONS] URL
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `url`    | str  | yes      |         | Its URL.    |

Options:

| Option             | Type      | Required | Default | Description                                                   |
| ------------------ | --------- | -------- | ------- | ------------------------------------------------------------- |
| `--output`, `-o`   | list[str] | no       |         | File to export to, by extension, e.g., a .pdf, .png, or .csv. |
| `--edit-time-path` | str       | no       |         | Where to record when it was last edited.                      |

<a id="command-group-update"></a>

### `calkit update`

Update objects.

| Command                                               | Description                                                                          |
| ----------------------------------------------------- | ------------------------------------------------------------------------------------ |
| [`devcontainer`](#subcommand-update-devcontainer)     | Update a project's devcontainer to match this version of Calkit's spec.              |
| [`license`](#subcommand-update-license)               | Update license with a reasonable default (MIT for code, CC-BY-4.0 for other files).  |
| [`release`](#subcommand-update-release)               | Update a release.                                                                    |
| [`vscode-config`](#subcommand-update-vscode-config)   | Update a project's VS Code config to match this version of Calkit's recommendations. |
| [`github-actions`](#subcommand-update-github-actions) | Update a project's GitHub Actions to match this version of Calkit's recommendations. |
| [`notebook`](#subcommand-update-notebook)             | Update notebook information.                                                         |
| [`markdown`](#subcommand-update-markdown)             | Update Markdown files' values and included text, and check their imported images.    |
| [`agent-skills`](#subcommand-update-agent-skills)     | Update Calkit's plugin in each coding agent on this machine.                         |
| [`uv-env`](#subcommand-update-uv-env)                 | Update a uv environment.                                                             |
| [`pixi-env`](#subcommand-update-pixi-env)             | Update a pixi environment.                                                           |
| [`julia-env`](#subcommand-update-julia-env)           | Update a Julia environment.                                                          |
| [`conda-env`](#subcommand-update-conda-env)           | Update a conda environment spec file.                                                |
| [`docker-env`](#subcommand-update-docker-env)         | Update a docker environment.                                                         |
| [`latex-image`](#subcommand-update-latex-image)       | Point LaTeX environments at Calkit's pinned LaTeX image.                             |
| [`slurm-env`](#subcommand-update-slurm-env)           | Update a SLURM environment.                                                          |
| [`env`](#subcommand-update-env)                       | Update an environment.                                                               |
| [`environment`](#subcommand-update-environment)       | Update an environment.                                                               |
| [`stage`](#subcommand-update-stage)                   | Update a pipeline stage in calkit.yaml, or mark it up to date.                       |
| [`figure`](#subcommand-update-figure)                 | Update a figure entry in calkit.yaml.                                                |
| [`question`](#subcommand-update-question)             | Update a question in calkit.yaml, or verify or validate it.                          |
| [`path-storage`](#subcommand-update-path-storage)     | Move paths between Git and DVC storage without rerunning anything.                   |
| [`dataset`](#subcommand-update-dataset)               | Update a dataset entry in calkit.yaml.                                               |
| [`hub`](#subcommand-update-hub)                       | Connect this project to a Calkit hub.                                                |
| [`comment`](#subcommand-update-comment)               | Reply to, resolve, or reopen a review comment thread, printing its ID.               |

<a id="subcommand-update-devcontainer"></a>

#### `calkit update devcontainer`

Update a project's devcontainer to match this version of Calkit's spec.

Usage:

```text
calkit update devcontainer [OPTIONS]
```

Options:

| Option        | Type    | Required | Default | Description                                                       |
| ------------- | ------- | -------- | ------- | ----------------------------------------------------------------- |
| `--wdir`      | str     | no       |         | Working directory. By default will run current working directory. |
| `--no-commit` | boolean | no       | False   | Do not create a Git commit for the updated devcontainer.          |

<a id="subcommand-update-license"></a>

#### `calkit update license`

Update license with a reasonable default (MIT for code, CC-BY-4.0 for other files).

Usage:

```text
calkit update license [OPTIONS]
```

Options:

| Option                     | Type    | Required | Default | Description                                                                 |
| -------------------------- | ------- | -------- | ------- | --------------------------------------------------------------------------- |
| `--copyright-holder`, `-c` | str     | no       |         | Copyright holder, e.g., your full name. Defaults to Git's user.name config. |
| `--no-commit`              | boolean | no       | False   | Do not create a Git commit for the updated license.                         |

<a id="subcommand-update-release"></a>

#### `calkit update release`

Update a release.

Usage:

```text
calkit update release [OPTIONS]
```

Options:

| Option           | Type    | Required | Default | Description                                |
| ---------------- | ------- | -------- | ------- | ------------------------------------------ |
| `--name`, `-n`   | str     | no       |         | Release name.                              |
| `--latest`       | boolean | no       | False   | Update latest release.                     |
| `--delete`       | boolean | no       | False   | Delete release.                            |
| `--publish`      | boolean | no       | False   | Publish the release.                       |
| `--reupload`     | boolean | no       | False   | Reupload files.                            |
| `--no-github`    | boolean | no       | False   | Do not create a release on GitHub.         |
| `--no-push-tags` | boolean | no       | False   | Do not push Git tags to remote repository. |

<a id="subcommand-update-vscode-config"></a>

#### `calkit update vscode-config`

Update a project's VS Code config to match this version of Calkit's recommendations.

Usage:

```text
calkit update vscode-config [OPTIONS]
```

Options:

| Option        | Type    | Required | Default | Description                                                       |
| ------------- | ------- | -------- | ------- | ----------------------------------------------------------------- |
| `--wdir`      | str     | no       |         | Working directory. By default will run current working directory. |
| `--no-commit` | boolean | no       | False   | Do not create a Git commit for the updated VS Code config.        |

<a id="subcommand-update-github-actions"></a>

#### `calkit update github-actions`

Update a project's GitHub Actions to match this version of Calkit's recommendations.

Every existing workflow that uses a Calkit action is updated in place, pinning the action to this version of Calkit, so this is safe to rerun after upgrading. A project without one that runs the pipeline gets one.

Usage:

```text
calkit update github-actions [OPTIONS]
```

Options:

| Option        | Type      | Required | Default | Description                                                                                                                   |
| ------------- | --------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `--wdir`      | str       | no       |         | Working directory. By default will run current working directory.                                                             |
| `--no-commit` | boolean   | no       | False   | Do not create a Git commit for the updated GitHub Actions.                                                                    |
| `--on`        | list[str] | no       |         | Event that runs the workflow, e.g., push or workflow_dispatch; repeat for more. An existing workflow's are kept if not given. |

<a id="subcommand-update-notebook"></a>

#### `calkit update notebook`

Update notebook information.

Updates the notebook's environment association in either the 'notebooks' section or the appropriate 'pipeline' stage, depending on whether the notebook has a corresponding pipeline stage.

Usage:

```text
calkit update notebook [OPTIONS] NOTEBOOK-PATH
```

Arguments:

| Argument        | Type | Required | Default | Description                                       |
| --------------- | ---- | -------- | ------- | ------------------------------------------------- |
| `notebook_path` | str  | yes      |         | Path to the notebook file (relative to workspace) |

Options:

| Option      | Type    | Required | Default | Description                                     |
| ----------- | ------- | -------- | ------- | ----------------------------------------------- |
| `--set-env` | str     | no       |         | Environment name to associate with the notebook |
| `--json`    | boolean | no       | False   | Output result as JSON.                          |

<a id="subcommand-update-markdown"></a>

#### `calkit update markdown`

Update Markdown files' values and included text, and check their imported images.

What each include holds, e.g., between '<!-- calkit include path=README.md section=results -->' and '<!-- /calkit include -->', is rewritten from the section, fragment, or whole file it names, unless it was edited there, which that would undo. Each value marker's text, e.g., the 0.29 in '<!-- ckvalue results.json rms .2f -->0.29<!-- /ckvalue -->', is rewritten from the JSON, YAML, or TOML results file and key it names. A format written in brackets, 'ckvalue[.2f] ...', as LaTeX's \ckvalue takes one, is moved after the key. Nothing else in the file changes. This is the update 'calkit run' makes after running the pipeline, for a project without one, e.g., one whose results are imported.

Each local image a file shows that calkit.yaml records as imported, including one written from the project root like /images/fig.png, is checked against what the import fetched: it should exist and not have been edited since. Images are only checked, never changed; 'calkit sync import' is what brings in a newer version.

Usage:

```text
calkit update markdown [OPTIONS] [PATHS...]
```

Arguments:

| Argument | Type      | Required | Default | Description                                                              |
| -------- | --------- | -------- | ------- | ------------------------------------------------------------------------ |
| `paths`  | list[str] | no       |         | Markdown files to update. Defaults to those declared as markdown stages. |

Options:

| Option            | Type    | Required | Default | Description                                                                                                                                                                      |
| ----------------- | ------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--check`         | boolean | no       | False   | Change nothing, and fail if any file shows a value its results file no longer holds, text that's no longer what it includes, or an imported image that doesn't match its import. |
| `--allow-missing` | boolean | no       | False   | Leave a file's values as they are if any can't be read, e.g., from results not made yet.                                                                                         |

<a id="subcommand-update-agent-skills"></a>

#### `calkit update agent-skills`

Update Calkit's plugin in each coding agent on this machine.

Copies of the skills in `~/.agents/skills` are removed, since they shadow or duplicate the plugin's.

Usage:

```text
calkit update agent-skills [OPTIONS]
```

Options:

| Option          | Type    | Required | Default | Description                                                                        |
| --------------- | ------- | -------- | ------- | ---------------------------------------------------------------------------------- |
| `--copy`        | boolean | no       | False   | Copy the skills to `~/.agents/skills` instead, for agents without Calkit's plugin. |
| `--quiet`, `-q` | boolean | no       | False   | Suppress non-essential output.                                                     |

<a id="subcommand-update-uv-env"></a>

#### `calkit update uv-env`

Update a uv environment.

Usage:

```text
calkit update uv-env [OPTIONS]
```

Options:

| Option             | Type      | Required | Default | Description                                             |
| ------------------ | --------- | -------- | ------- | ------------------------------------------------------- |
| `--name`, `-n`     | str       | yes      |         | Environment name.                                       |
| `--add`            | list[str] | no       |         | Add a package.                                          |
| `--remove`, `--rm` | list[str] | no       |         | Remove a package.                                       |
| `--no-check`       | boolean   | no       | False   | Skip checking (syncing) the environment after updating. |

<a id="subcommand-update-pixi-env"></a>

#### `calkit update pixi-env`

Update a pixi environment.

Usage:

```text
calkit update pixi-env [OPTIONS]
```

Options:

| Option                     | Type      | Required | Default | Description                                             |
| -------------------------- | --------- | -------- | ------- | ------------------------------------------------------- |
| `--name`, `-n`             | str       | yes      |         | Environment name.                                       |
| `--add`                    | list[str] | no       |         | Add a conda package.                                    |
| `--remove`, `--rm`         | list[str] | no       |         | Remove a conda package.                                 |
| `--add-pip`                | list[str] | no       |         | Add a PyPI package.                                     |
| `--remove-pip`, `--rm-pip` | list[str] | no       |         | Remove a PyPI package.                                  |
| `--no-check`               | boolean   | no       | False   | Skip checking (syncing) the environment after updating. |

<a id="subcommand-update-julia-env"></a>

#### `calkit update julia-env`

Update a Julia environment.

Usage:

```text
calkit update julia-env [OPTIONS]
```

Options:

| Option             | Type      | Required | Default | Description                                             |
| ------------------ | --------- | -------- | ------- | ------------------------------------------------------- |
| `--name`, `-n`     | str       | yes      |         | Environment name.                                       |
| `--add`            | list[str] | no       |         | Add a package.                                          |
| `--remove`, `--rm` | list[str] | no       |         | Remove a package.                                       |
| `--no-check`       | boolean   | no       | False   | Skip checking (syncing) the environment after updating. |

<a id="subcommand-update-conda-env"></a>

#### `calkit update conda-env`

Update a conda environment spec file.

Usage:

```text
calkit update conda-env [OPTIONS]
```

Options:

| Option                     | Type      | Required | Default | Description                                             |
| -------------------------- | --------- | -------- | ------- | ------------------------------------------------------- |
| `--name`, `-n`             | str       | yes      |         | Environment name.                                       |
| `--add`                    | list[str] | no       |         | Add a conda package.                                    |
| `--remove`, `--rm`         | list[str] | no       |         | Remove a conda package.                                 |
| `--add-pip`                | list[str] | no       |         | Add a pip package.                                      |
| `--remove-pip`, `--rm-pip` | list[str] | no       |         | Remove a pip package.                                   |
| `--no-check`               | boolean   | no       | False   | Skip checking (syncing) the environment after updating. |

<a id="subcommand-update-docker-env"></a>

#### `calkit update docker-env`

Update a docker environment.

Usage:

```text
calkit update docker-env [OPTIONS]
```

Options:

| Option               | Type    | Required | Default | Description                                                                                                                                                          |
| -------------------- | ------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`       | str     | yes      |         | Environment name.                                                                                                                                                    |
| `--image`            | str     | no       |         | Docker image name/tag.                                                                                                                                               |
| `--registry`         | str     | no       |         | Registry prefix to push images to and pull them from, or 'ghcr.io' for the project's own namespace in the GitHub Container Registry, or 'none' to keep images local. |
| `--lock`, `--relock` | boolean | no       | False   | Rebuild or repull the image and write fresh lock files for every architecture.                                                                                       |

<a id="subcommand-update-latex-image"></a>

#### `calkit update latex-image`

Point LaTeX environments at Calkit's pinned LaTeX image.

Updates Docker environments that use Calkit or TeX Live's LaTeX images, including ones a switch defines in place, then relocks them.

Usage:

```text
calkit update latex-image
```

<a id="subcommand-update-slurm-env"></a>

#### `calkit update slurm-env`

Update a SLURM environment.

Usage:

```text
calkit update slurm-env [OPTIONS]
```

Options:

| Option                  | Type      | Required | Default | Description                                                                                   |
| ----------------------- | --------- | -------- | ------- | --------------------------------------------------------------------------------------------- |
| `--name`, `-n`          | str       | yes      |         | Environment name.                                                                             |
| `--host`                | str       | no       |         | SLURM host.                                                                                   |
| `--add-default-option`  | list[str] | no       |         | Add a default sbatch option.                                                                  |
| `--rm-default-option`   | list[str] | no       |         | Remove a default sbatch option.                                                               |
| `--set-default-options` | list[str] | no       |         | Replace default options list.                                                                 |
| `--add-default-setup`   | list[str] | no       |         | Add a default setup command.                                                                  |
| `--rm-default-setup`    | list[str] | no       |         | Remove a default setup command.                                                               |
| `--set-default-setup`   | list[str] | no       |         | Replace default setup list.                                                                   |
| `--max-concurrent-jobs` | int       | no       |         | Maximum number of this project's jobs allowed in the queue at once, or 0 to remove the limit. |

<a id="subcommand-update-env"></a>

#### `calkit update env`

Update an environment.

Supports relocking any environment, and adding packages to Julia and Nix (flake) envs.

Usage:

```text
calkit update env [OPTIONS]
```

Options:

| Option                   | Type      | Required | Default | Description                                                                                                                                                                                       |
| ------------------------ | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`           | str       | yes      |         | Name of the environment to update                                                                                                                                                                 |
| `--add`, `--add-package` | list[str] | no       |         | Package to add to the environment. Repeat the flag for multiple packages.                                                                                                                         |
| `--lock`, `--relock`     | boolean   | no       | False   | Rebuild the environment from its spec and lock it again, taking the newest versions the spec allows, or for a system environment, lock it to this machine. Reruns every stage that depends on it. |

<a id="subcommand-update-environment"></a>

#### `calkit update environment`

Update an environment.

Supports relocking any environment, and adding packages to Julia and Nix (flake) envs.

Usage:

```text
calkit update environment [OPTIONS]
```

Options:

| Option                   | Type      | Required | Default | Description                                                                                                                                                                                       |
| ------------------------ | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`           | str       | yes      |         | Name of the environment to update                                                                                                                                                                 |
| `--add`, `--add-package` | list[str] | no       |         | Package to add to the environment. Repeat the flag for multiple packages.                                                                                                                         |
| `--lock`, `--relock`     | boolean   | no       | False   | Rebuild the environment from its spec and lock it again, taking the newest versions the spec allows, or for a system environment, lock it to this machine. Reruns every stage that depends on it. |

<a id="subcommand-update-stage"></a>

#### `calkit update stage`

Update a pipeline stage in calkit.yaml, or mark it up to date.

Marking a stage up to date is recorded with your Git name and email, the time, and what was out of date, in .calkit/stage-runs.json, until the stage is next run. Use it for outputs made before the stage was added to the pipeline, or for a change that can't affect them.

Usage:

```text
calkit update stage [OPTIONS] NAMES...
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                                       |
| -------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------- |
| `names`  | list[str] | yes      |         | Stage name. With --mark-repro, can be several, or items of an iterated stage, e.g., 'stage@item'. |

Options:

| Option                | Type      | Required | Default | Description                                                                                                                                                 |
| --------------------- | --------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--environment`, `-e` | str       | no       |         | Set environment.                                                                                                                                            |
| `--add-input`         | list[str] | no       |         | Add an input path.                                                                                                                                          |
| `--rm-input`          | list[str] | no       |         | Remove an input path.                                                                                                                                       |
| `--set-inputs`        | list[str] | no       |         | Replace the inputs list.                                                                                                                                    |
| `--set-outputs`       | list[str] | no       |         | Replace DVC outputs list (paths only, storage=dvc).                                                                                                         |
| `--set-outputs-git`   | list[str] | no       |         | Replace Git-tracked outputs list.                                                                                                                           |
| `--add-output`        | list[str] | no       |         | Add a DVC-tracked output path.                                                                                                                              |
| `--rm-output`         | list[str] | no       |         | Remove an output path.                                                                                                                                      |
| `--mark-repro`        | str       | no       |         | Vouch that running the stage now would reproduce the outputs that are here, so it's up to date without a run, and say why, e.g., 'Only renamed a variable.' |

<a id="subcommand-update-figure"></a>

#### `calkit update figure`

Update a figure entry in calkit.yaml.

Usage:

```text
calkit update figure [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description              |
| -------- | ---- | -------- | ------- | ------------------------ |
| `path`   | str  | yes      |         | Path to the figure file. |

Options:

| Option                | Type      | Required | Default | Description                                                                                                                                                                           |
| --------------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--imported-from`     | str       | no       |         | Where this came from, as a URL, a DOI, a Git clone URL, a Calkit project path, or, failing all of those, a description in words. Which one it is is worked out from how it's written. |
| `--imported-from-url` | str       | no       |         | URL the figure was imported from.                                                                                                                                                     |
| `--stage`             | str       | no       |         | Name of the pipeline stage that produces this figure.                                                                                                                                 |
| `--created-by-email`  | str       | no       |         | Email of whoever made this figure, for one drawn by hand rather than produced by a stage.                                                                                             |
| `--created-by-name`   | str       | no       |         | Name of whoever made this figure.                                                                                                                                                     |
| `--created-by-orcid`  | str       | no       |         | ORCID of whoever made this figure.                                                                                                                                                    |
| `--created-with-ai`   | list[str] | no       |         | Generative AI tool they used, e.g. 'Claude Opus 5'. Repeat for several.                                                                                                               |

<a id="subcommand-update-question"></a>

#### `calkit update question`

Update a question in calkit.yaml, or verify or validate it.

A sign-off is recorded with your Git name and email and the time, replaces any earlier one of yours of the same kind, and applies to the question as updated by this command.

Usage:

```text
calkit update question [OPTIONS] QUESTION
```

Arguments:

| Argument   | Type | Required | Default | Description                                                                          |
| ---------- | ---- | -------- | ------- | ------------------------------------------------------------------------------------ |
| `question` | str  | yes      |         | The question's 1-based position, as 'calkit list questions' numbers it, or its name. |

Options:

| Option         | Type      | Required | Default | Description                                                                                                                                               |
| -------------- | --------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--hypothesis` | str       | no       |         | New hypothesis.                                                                                                                                           |
| `--approach`   | str       | no       |         | One sentence on how the question is answered.                                                                                                             |
| `--answer`     | str       | no       |         | New answer. One that picks its wording from the evidence is written in calkit.yaml.                                                                       |
| `--notes`      | str       | no       |         | New notes on the question.                                                                                                                                |
| `--verify`     | str       | no       |         | Sign off that the pipeline stages behind the evidence implement the approach correctly, with what you checked, e.g., 'fit.py fits both models as stated.' |
| `--validate`   | str       | no       |         | Sign off that the approach suits the question and the evidence justifies the answer, with what you checked, e.g., 'The linear fit's residuals curve.'     |
| `--with-ai`    | list[str] | no       |         | A generative AI tool used in verifying or validating, e.g., 'Claude Opus 5'. Can be given more than once.                                                 |

<a id="subcommand-update-path-storage"></a>

#### `calkit update path-storage`

Move paths between Git and DVC storage without rerunning anything.

A pipeline output's storage is changed where the pipeline declares it, e.g., an output's 'storage' or a LaTeX stage's 'pdf_storage', and a file added on its own is added again with the other system. Either way it's untracked from where it was, so it isn't left in both. The changes are committed, leaving out anything else already staged. With --no-commit, the tracking changes are staged, and calkit.yaml and dvc.yaml are left to commit.

Usage:

```text
calkit update path-storage [OPTIONS] PATHS...
```

Arguments:

| Argument | Type      | Required | Default | Description                                     |
| -------- | --------- | -------- | ------- | ----------------------------------------------- |
| `paths`  | list[str] | yes      |         | Files or directories to move, from the project. |

Options:

| Option        | Type    | Required | Default | Description                      |
| ------------- | ------- | -------- | ------- | -------------------------------- |
| `--to`, `-t`  | str     | yes      |         | Where to store them: git or dvc. |
| `--no-commit` | boolean | no       | False   | Do not commit changes to repo.   |

<a id="subcommand-update-dataset"></a>

#### `calkit update dataset`

Update a dataset entry in calkit.yaml.

Usage:

```text
calkit update dataset [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description               |
| -------- | ---- | -------- | ------- | ------------------------- |
| `path`   | str  | yes      |         | Path to the dataset file. |

Options:

| Option                     | Type      | Required | Default | Description                                                                                                                                                                           |
| -------------------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--imported-from`          | str       | no       |         | Where this came from, as a URL, a DOI, a Git clone URL, a Calkit project path, or, failing all of those, a description in words. Which one it is is worked out from how it's written. |
| `--imported-from-url`      | str       | no       |         | URL the dataset was imported from.                                                                                                                                                    |
| `--imported-from-doi`      | str       | no       |         | DOI the dataset was imported from, e.g. 10.5281/zenodo.1.                                                                                                                             |
| `--imported-from-git-url`  | str       | no       |         | Clone URL of the Git repo the dataset was imported from.                                                                                                                              |
| `--imported-from-git-ref`  | str       | no       |         | Branch, tag, or commit to follow, e.g. 'main'. The commit it resolves to is recorded in .calkit/imports.json by 'calkit sync import', not here.                                       |
| `--imported-from-git-path` | str       | no       |         | Path within that repo, if it isn't the whole thing.                                                                                                                                   |
| `--imported-from-date`     | %Y-%m-%d  | no       |         | Date it was downloaded, as YYYY-MM-DD.                                                                                                                                                |
| `--stage`                  | str       | no       |         | Name of the pipeline stage that produces this dataset.                                                                                                                                |
| `--created-by-email`       | str       | no       |         | Email of whoever collected this data, for one collected for the project rather than imported or computed.                                                                             |
| `--created-by-name`        | str       | no       |         | Name of whoever collected this data.                                                                                                                                                  |
| `--created-by-orcid`       | str       | no       |         | ORCID of whoever collected this data.                                                                                                                                                 |
| `--created-with-ai`        | list[str] | no       |         | Generative AI tool they used, e.g. 'Claude Opus 5'. Repeat for several.                                                                                                               |

<a id="subcommand-update-hub"></a>

#### `calkit update hub`

Connect this project to a Calkit hub.

Creates the project on the hub if it isn't there, then points DVC at the hub's storage so data and outputs have somewhere to go. This is what 'calkit new project --hub' does at creation time, for a project that was created without it.

A project that already has a Git remote keeps it: the hub adopts that repository rather than creating a second one for the same work. One with no remote is offered a new repository, since otherwise there is nowhere to push code, unless it's in a folder of a larger repo, which has to get a remote of its own first.

Usage:

```text
calkit update hub [OPTIONS] [HUB]
```

Arguments:

| Argument | Type | Required | Default | Description                                                                                                                                              |
| -------- | ---- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `hub`    | str  | no       |         | Hub to connect this project to, e.g., 'calkit.io'. Defaults to the one already set for the project, else the 'default_hub' config value, else calkit.io. |

Options:

| Option          | Type    | Required | Default | Description                                                                                                                     |
| --------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `--public`      | boolean | no       | False   | Create the project as public.                                                                                                   |
| `--create-repo` | boolean | no       | False   | Let the hub create a Git repository without asking, for a project that has no remote. Asked about interactively when not given. |
| `--no-commit`   | boolean | no       | False   | Do not commit the changes.                                                                                                      |

<a id="subcommand-update-comment"></a>

#### `calkit update comment`

Reply to, resolve, or reopen a review comment thread, printing its ID.

Usage:

```text
calkit update comment [OPTIONS] [PATH]
```

Arguments:

| Argument | Type | Required | Default | Description                                  |
| -------- | ---- | -------- | ------- | -------------------------------------------- |
| `path`   | str  | no       |         | File the thread is in, if not found by --id. |

Options:

| Option          | Type    | Required | Default | Description                                                         |
| --------------- | ------- | -------- | ------- | ------------------------------------------------------------------- |
| `--id`          | str     | no       |         | ID of the thread, which finds it in any of the project's documents. |
| `--line`, `-l`  | int     | no       |         | Number of any line in the thread.                                   |
| `--reply`, `-r` | str     | no       |         | Reply to the thread.                                                |
| `--resolve`     | boolean | no       | False   | Mark the thread resolved.                                           |
| `--reopen`      | boolean | no       | False   | Mark the thread open again.                                         |
| `--author`      | str     | no       |         | Defaults to Git's user.name.                                        |
| `--email`       | str     | no       |         | Defaults to Git's user.email.                                       |

<a id="command-group-check"></a>

### `calkit check`

Check things.

| Command                                                     | Description                                                                                                  |
| ----------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| [`repro`](#subcommand-check-repro)                          | Check the reproducibility of a project.                                                                      |
| [`environment`](#subcommand-check-environment)              | Check that an environment is up-to-date.                                                                     |
| [`julia-env`](#subcommand-check-julia-env)                  | Check a Julia environment and instantiate only when project, manifest, and package cache state have changed. |
| [`environments`](#subcommand-check-environments)            | Check that the project's environments are up to date.                                                        |
| [`envs`](#subcommand-check-envs)                            | Check that all environments are up-to-date.                                                                  |
| [`renv`](#subcommand-check-renv)                            | Check an renv R environment, initializing if needed.                                                         |
| [`docker-env`](#subcommand-check-docker-env)                | Check that Docker environment is up-to-date.                                                                 |
| [`conda-env`](#subcommand-check-conda-env)                  | Check a conda environment and rebuild if necessary.                                                          |
| [`venv`](#subcommand-check-venv)                            | Check a Python virtual environment (uv or virtualenv).                                                       |
| [`matlab-docker-env`](#subcommand-check-matlab-docker-env)  | Check a MATLAB Docker environment matches its spec and export a JSON lock file.                              |
| [`reqs\|requirements`](#subcommand-check-reqs-requirements) | Check that this machine meets the project's requirements.                                                    |
| [`stage-runs`](#subcommand-check-stage-runs)                | Check each stage in dvc.lock matches the recorded run that made it.                                          |
| [`env-vars`](#subcommand-check-env-vars)                    | Check that the project's required environmental variables exist.                                             |
| [`pipeline`](#subcommand-check-pipeline)                    | Check that the project pipeline is defined correctly.                                                        |
| [`storage`](#subcommand-check-storage)                      | Check that paths are tracked where they're declared to be stored.                                            |
| [`call`](#subcommand-check-call)                            | Check that a command succeeds and run an alternate if not.                                                   |
| [`questions`](#subcommand-check-questions)                  | Check that answered questions are backed by current evidence.                                                |
| [`references\|refs`](#subcommand-check-references-refs)     | Check that the references a document cites are real.                                                         |
| [`kit`](#subcommand-check-kit)                              | Unpack the kit embedded in a file, rerun its pipeline, and check the file comes out the same.                |
| [`document\|doc`](#subcommand-check-document-doc)           | Check documents (every check if none given).                                                                 |

<a id="subcommand-check-repro"></a>

#### `calkit check repro`

Check the reproducibility of a project.

Values quoted from references with \ckrefval are checked against the references' PDFs, from a file the collection names, Zotero, or an open-access copy downloaded into .calkit/local, which isn't stored in the project. So are numbers typed into a sentence citing a reference.

Reports one line per check. Where a line counts something, ask for that category to see what it counted, e.g., 'calkit check repro -c retyped' for values in a manuscript the pipeline already computes.

Exits with an error when the project types out a value its own pipeline computes, which is a defect rather than a matter of taste. Everything else here is advice and does not affect the exit code.

Usage:

```text
calkit check repro [OPTIONS]
```

Options:

| Option             | Type      | Required | Default | Description                                                                                                          |
| ------------------ | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------- |
| `--wdir`           | str       | no       | .       | Project working directory.                                                                                           |
| `--category`, `-c` | list[str] | no       |         | Show the findings behind one summary line instead of the summary. Can be specified multiple times.                   |
| `--json`           | boolean   | no       | False   | Output result as JSON.                                                                                               |
| `--offline`        | boolean   | no       | False   | Don't download open-access copies of references to check values quoted from them, or the Calkit Cloud's Zotero PDFs. |

<a id="subcommand-check-environment"></a>

#### `calkit check environment`

Check that an environment is up-to-date.

An environment is also rebuilt when one of its 'inputs' changes.

Usage:

```text
calkit check environment [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description                                                                                                |
| ----------------- | ------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`    | str     | yes      |         | Name of the environment to check.                                                                          |
| `--verbose`, `-v` | boolean | no       | False   | Print verbose output.                                                                                      |
| `--force`, `-f`   | boolean | no       | False   | Rebuild the environment from scratch, e.g., after something it was built from changed outside the project. |

<a id="subcommand-check-julia-env"></a>

#### `calkit check julia-env`

Check a Julia environment and instantiate only when project, manifest, and package cache state have changed.

Usage:

```text
calkit check julia-env [OPTIONS] [ENV-PATH]
```

Arguments:

| Argument   | Type | Required | Default      | Description                      |
| ---------- | ---- | -------- | ------------ | -------------------------------- |
| `env_path` | str  | no       | Project.toml | Path to Julia Project.toml file. |

Options:

| Option      | Type    | Required | Default | Description                            |
| ----------- | ------- | -------- | ------- | -------------------------------------- |
| `--julia`   | str     | no       |         | Julia version to enforce (e.g., 1.11). |
| `--verbose` | boolean | no       | False   | Print verbose output.                  |

<a id="subcommand-check-environments"></a>

#### `calkit check environments`

Check that the project's environments are up to date.

Subprojects' environments are checked too, as 'calkit run' does, and so are those that stages' scripts declare.

Usage:

```text
calkit check environments [OPTIONS]
```

Options:

| Option      | Type    | Required | Default | Description           |
| ----------- | ------- | -------- | ------- | --------------------- |
| `--verbose` | boolean | no       | False   | Print verbose output. |

<a id="subcommand-check-envs"></a>

#### `calkit check envs`

Check that all environments are up-to-date.

Usage:

```text
calkit check envs [OPTIONS]
```

Options:

| Option      | Type    | Required | Default | Description           |
| ----------- | ------- | -------- | ------- | --------------------- |
| `--verbose` | boolean | no       | False   | Print verbose output. |

<a id="subcommand-check-renv"></a>

#### `calkit check renv`

Check an renv R environment, initializing if needed.

Usage:

```text
calkit check renv [OPTIONS] ENV-PATH
```

Arguments:

| Argument   | Type | Required | Default | Description                                             |
| ---------- | ---- | -------- | ------- | ------------------------------------------------------- |
| `env_path` | str  | yes      |         | Path to DESCRIPTION file or renv environment directory. |

Options:

| Option        | Type    | Required | Default | Description                             |
| ------------- | ------- | -------- | ------- | --------------------------------------- |
| `--verbose`   | boolean | no       | False   | Print verbose output.                   |
| `--r-version` | str     | no       |         | R version; defaults to the lock file's. |

<a id="subcommand-check-docker-env"></a>

#### `calkit check docker-env`

Check that Docker environment is up-to-date.

Usage:

```text
calkit check docker-env [OPTIONS] TAG
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `tag`    | str  | yes      |         | Image tag.  |

Options:

| Option             | Type      | Required | Default | Description                                                                                                                                                       |
| ------------------ | --------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `-i`, `--input`    | str       | no       |         | Path to input Dockerfile, if applicable.                                                                                                                          |
| `--output`, `-o`   | str       | no       |         | Path to which existing environment should be exported. If not specified, will have the same filename with '-lock' appended to it, keeping the same extension.     |
| `--input`          | list[str] | no       |         | Alternative lock file input paths to read.                                                                                                                        |
| `--input-delete`   | list[str] | no       |         | Alternative lock input file paths to read and remove (i.e., legacy paths).                                                                                        |
| `--platform`       | str       | no       |         | Platform to pull and run the image as, e.g., 'linux/amd64'. Also used when building, unless --platform-build says otherwise.                                      |
| `--user`           | str       | no       |         | Which user to run the container as.                                                                                                                               |
| `--wdir`           | str       | no       |         | Working directory inside the container.                                                                                                                           |
| `--dep`, `-d`      | list[str] | no       |         | Declare an explicit dependency for this Docker image.                                                                                                             |
| `--env-var`, `-e`  | list[str] | no       |         | Declare an explicit environment variable for the container.                                                                                                       |
| `--port`, `-p`     | list[str] | no       |         | Declare an explicit port for the container.                                                                                                                       |
| `--gpus`, `-g`     | str       | no       |         | Declare an explicit GPU requirement for the container.                                                                                                            |
| `--arg`, `-a`      | list[str] | no       |         | Declare an explicit run argument for the container.                                                                                                               |
| `--platform-build` | list[str] | no       |         | Platform to build the image for, as opposed to --platform, which is the one it's pulled and run as. Repeat for a multi-platform image, which requires a registry. |
| `--registry`       | str       | no       |         | Registry prefix to push built images to and pull them from, e.g., 'ghcr.io/someone/some-project', or 'none' to disable.                                           |
| `--lock-arch`      | list[str] | no       |         | Architecture to write an additional lock file for, alongside this machine's, or with --platform, the platform's, e.g., 'amd64'.                                   |
| `--quiet`, `-q`    | boolean   | no       | False   | Be quiet.                                                                                                                                                         |
| `--rebuild`        | boolean   | no       | False   | Build the image from scratch, pulling its base image, rather than reusing a cached or locked one.                                                                 |

<a id="subcommand-check-conda-env"></a>

#### `calkit check conda-env`

Check a conda environment and rebuild if necessary.

Usage:

```text
calkit check conda-env [OPTIONS]
```

Options:

| Option           | Type      | Required | Default         | Description                                                                                                                                                   |
| ---------------- | --------- | -------- | --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--file`, `-f`   | str       | no       | environment.yml | Path to conda environment YAML file.                                                                                                                          |
| `--output`, `-o` | str       | no       |                 | Path to which existing environment should be exported. If not specified, will have the same filename with '-lock' appended to it, keeping the same extension. |
| `--input`        | list[str] | no       |                 | Alternative lock file input paths.                                                                                                                            |
| `--input-delete` | list[str] | no       |                 | Alternative lock file input paths to delete after use.                                                                                                        |
| `--relaxed`      | boolean   | no       | False           | Treat conda and pip dependencies as equivalent.                                                                                                               |
| `--quiet`, `-q`  | boolean   | no       | False           | Be quiet.                                                                                                                                                     |
| `--prefix`       | str       | no       |                 | Where the environment is kept, overriding the spec's.                                                                                                         |

<a id="subcommand-check-venv"></a>

#### `calkit check venv`

Check a Python virtual environment (uv or virtualenv).

Usage:

```text
calkit check venv [OPTIONS] [PATH]
```

Arguments:

| Argument | Type | Required | Default          | Description                |
| -------- | ---- | -------- | ---------------- | -------------------------- |
| `path`   | str  | no       | requirements.txt | Path to requirements file. |

Options:

| Option           | Type      | Required | Default | Description                                                                                                                                                   |
| ---------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--prefix`       | str       | no       | .venv   | Prefix.                                                                                                                                                       |
| `--output`, `-o` | str       | no       |         | Path to which existing environment should be exported. If not specified, will have the same filename with '-lock' appended to it, keeping the same extension. |
| `--input`        | list[str] | no       |         | Alternative lock file input paths.                                                                                                                            |
| `--input-delete` | list[str] | no       |         | Alternative lock file input paths to delete after use.                                                                                                        |
| `--wdir`         | str       | no       |         | Working directory. Defaults to current working directory.                                                                                                     |
| `--uv`           | boolean   | no       | True    | Use uv.                                                                                                                                                       |
| `--python`       | str       | no       |         | Python version to specify if using uv.                                                                                                                        |
| `--quiet`        | boolean   | no       | False   | Do not print any output                                                                                                                                       |
| `--verbose`      | boolean   | no       | False   | Print verbose output.                                                                                                                                         |

<a id="subcommand-check-matlab-docker-env"></a>

#### `calkit check matlab-docker-env`

Check a MATLAB Docker environment matches its spec and export a JSON lock file.

Usage:

```text
calkit check matlab-docker-env [OPTIONS]
```

Options:

| Option           | Type    | Required | Default | Description                      |
| ---------------- | ------- | -------- | ------- | -------------------------------- |
| `--name`, `-n`   | str     | yes      |         | Environment name in calkit.yaml. |
| `--output`, `-o` | str     | yes      |         |                                  |
| `--rebuild`      | boolean | no       | False   | Rebuild the image from scratch.  |

<a id="subcommand-check-reqs-requirements"></a>

#### `calkit check reqs|requirements`

Check that this machine meets the project's requirements.

That's the project's own, and those of every stage and environment, including the app each environment is built with, e.g., Conda, and the one a stage's kind runs, e.g., Word, so this says whether the whole project can run here. One that runs in its stage's environment, e.g., Inkscape in a Docker one, is asked for there, which checks the environment first. Subprojects' are checked too. On a terminal, what's missing is offered, as by 'calkit run', and with '--install' it's installed or set up without asking. Those of an environment on another machine are checked there, by 'calkit run'.

With names, only requirements with those names are checked, e.g., 'calkit check reqs inkscape docker', to debug them. With '--env' too, each is an app looked for in that environment, by asking its version there, whether or not anything requires it, e.g., 'calkit check reqs soffice --env libreoffice'.

Usage:

```text
calkit check reqs|requirements [OPTIONS] [NAMES...]
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                          |
| -------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------ |
| `names`  | list[str] | no       |         | Only check requirements with these names, e.g., an app's, wherever they're declared. |

Options:

| Option        | Type    | Required | Default | Description                                                                                                                 |
| ------------- | ------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------- |
| `--env`, `-e` | str     | no       |         | Look for the apps named in this environment (rather than checking the project's requirements).                              |
| `--no-cache`  | boolean | no       | False   | Re-probe every setup requirement, ignoring (and clearing) the cache at .calkit/local/dep-checks.sqlite.                     |
| `--stale`     | boolean | no       | False   | Only check what 'calkit run' needs now: the project's requirements, and those of out-of-date stages and their environments. |
| `--install`   | boolean | no       | False   | Install or set up what's missing without asking, e.g., in CI: apps Calkit can install, fonts, and setup commands.           |

<a id="subcommand-check-stage-runs"></a>

#### `calkit check stage-runs`

Check each stage in dvc.lock matches the recorded run that made it.

A stage's entry in .calkit/stage-runs.json records a checksum of its dvc.lock entry after it ran, so one that disagrees got its dvc.lock entry some other way, e.g., 'dvc commit' after an output was edited, an edit or merge of dvc.lock, or running it outside Calkit. This catches mistakes and shortcuts, not forgery, since a matching entry can be written by anyone. Like DVC, it ignores the entries of stages no longer in the pipeline. Stages marked up to date with 'calkit update stage --mark-repro' are listed, with who vouched for them and why.

Usage:

```text
calkit check stage-runs
```

<a id="subcommand-check-env-vars"></a>

#### `calkit check env-vars`

Check that the project's required environmental variables exist.

Subprojects' are included, since they are read from the same environment.

Usage:

```text
calkit check env-vars [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description          |
| ----------------- | ------- | -------- | ------- | -------------------- |
| `--verbose`, `-v` | boolean | no       | False   | Print verbose output |

<a id="subcommand-check-pipeline"></a>

#### `calkit check pipeline`

Check that the project pipeline is defined correctly.

Subprojects' pipelines are checked too, since those are stages the project runs.

Usage:

```text
calkit check pipeline [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description                                                 |
| ----------------- | ------- | -------- | ------- | ----------------------------------------------------------- |
| `--compile`, `-c` | boolean | no       | False   | Compile the pipeline to DVC stages and merge into dvc.yaml. |

<a id="subcommand-check-storage"></a>

#### `calkit check storage`

Check that paths are tracked where they're declared to be stored.

That is, nothing is tracked by both Git and DVC, no pipeline output has a .dvc file of its own too or is in a directory one tracks, no pipeline output stored in Git, or file in one, is ignored by it, and nothing in Git is too large for it. Large files are only reported. With --fix, the pipeline's declarations, or a file's .dvc file, decide where each path belongs, and the changes are staged. Files Git ignores in an output stored in Git are added in spite of the rule, unless they're in the output's 'ignore' list or too large.

Usage:

```text
calkit check storage [OPTIONS]
```

Options:

| Option   | Type    | Required | Default | Description                                         |
| -------- | ------- | -------- | ------- | --------------------------------------------------- |
| `--fix`  | boolean | no       | False   | Move each path to where it's declared to be stored. |
| `--json` | boolean | no       | False   | Output the problems as JSON.                        |

<a id="subcommand-check-call"></a>

#### `calkit check call`

Check that a command succeeds and run an alternate if not.

Usage:

```text
calkit check call [OPTIONS] CMD
```

Arguments:

| Argument | Type | Required | Default | Description       |
| -------- | ---- | -------- | ------- | ----------------- |
| `cmd`    | str  | yes      |         | Command to check. |

Options:

| Option       | Type | Required | Default | Description                          |
| ------------ | ---- | -------- | ------- | ------------------------------------ |
| `--if-error` | str  | yes      |         | Command to run if there is an error. |

<a id="subcommand-check-questions"></a>

#### `calkit check questions`

Check that answered questions are backed by current evidence.

Reports, worst first: evidence that isn't there (never run, never pushed, or pinned to a Git ref that doesn't exist); broken references (a key that doesn't resolve, a placeholder that names no evidence, a label missing from the LaTeX, lines a cited file no longer has); evidence the pipeline would rebuild; and evidence from a frozen stage, or downstream of one, that no longer matches dvc.lock, which won't be rerun, unless the citation pins a git_ref. Subprojects' questions are checked too.

Evidence pinned with a git_ref is checked at that ref rather than in the working tree. Exits with an error if any answered question is missing evidence, broken, or out of date with the pipeline.

Usage:

```text
calkit check questions [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description                                                                           |
| ----------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------------- |
| `--wdir`          | str     | no       | .       | Project working directory.                                                            |
| `--verbose`, `-v` | boolean | no       | False   | List every answered question and its evidence, not only the ones needing attention.   |
| `--json`          | boolean | no       | False   | Output the report as JSON.                                                            |
| `--no-pipeline`   | boolean | no       | False   | Skip asking DVC which stages are out of date, which is the slowest part of the check. |

<a id="subcommand-check-references-refs"></a>

#### `calkit check references|refs`

Check that the references a document cites are real.

Reads citation keys from the document and the files it inputs, or, for a PDF, from the .tex or Markdown file it's built from, then resolves each against the bibliographies the document names, or the collections calkit.yaml declares if it names none. A .bib file has each of its entries checked instead, and so does the reference list printed in a PDF with no source, e.g., a manuscript sent for review. Each entry is looked up in Crossref, DataCite, OpenAlex, and arXiv. Reports, worst first: a key defined in no bibliography, so the citation cannot resolve; a DOI that isn't registered; an entry whose identifier resolves to a different work than it describes; and an entry no service has, which is what a fabricated citation looks like, though a venue that registers no DOIs looks the same and is named as such.

Answers are cached, so a rerun needs no network. A references-check pipeline stage runs this with --output and --responses, so its report is an output that goes stale when the document or a bibliography changes, and the responses it was based on are kept with it.

Exits with an error if a key resolves to no entry, a DOI isn't registered, or an entry contradicts the record it was found in. A reference that simply isn't indexed anywhere is reported but doesn't fail the check.

Usage:

```text
calkit check references|refs [OPTIONS] PATH
```

Arguments:

| Argument | Type | Required | Default | Description                                                                                                                                                     |
| -------- | ---- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `path`   | str  | yes      |         | What to check: a .tex or Markdown document, a PDF (via its source, or its printed reference list if it has none), or a .bib file, whose every entry is checked. |

Options:

| Option            | Type    | Required | Default | Description                                                                                                                                  |
| ----------------- | ------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `--wdir`          | str     | no       | .       | Project working directory.                                                                                                                   |
| `--verbose`, `-v` | boolean | no       | False   | List every cited reference, not only the ones needing attention.                                                                             |
| `--json`          | boolean | no       | False   | Output the report as JSON.                                                                                                                   |
| `--output`, `-o`  | str     | no       |         | Also write the report as JSON to this path.                                                                                                  |
| `--offline`       | boolean | no       | False   | Use only cached answers instead of calling out to Crossref, DataCite, OpenAlex, and arXiv.                                                   |
| `--refresh`       | boolean | no       | False   | Ignore cached answers and ask the services again.                                                                                            |
| `--responses`     | str     | no       |         | Reuse the services' responses from this file instead of the local cache, and record there the ones this check used, so it can be reproduced. |

<a id="subcommand-check-kit"></a>

#### `calkit check kit`

Unpack the kit embedded in a file, rerun its pipeline, and check the file comes out the same.

Inputs left out of the kit are pulled from the original project's storage first, which needs access to it. The pipeline is code, so look at what it runs before running a kit from someone you don't trust.

Usage:

```text
calkit check kit [OPTIONS] PATH [DEST-DIR]
```

Arguments:

| Argument   | Type | Required | Default | Description                                                                                                                   |
| ---------- | ---- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `path`     | str  | yes      |         | Path of a file with a calkit.                                                                                                 |
| `dest_dir` | str  | no       |         | Directory to unpack it into, or where it was unpacked before; defaults to a temporary one, removed if the file is reproduced. |

Options:

| Option        | Type    | Required | Default | Description                            |
| ------------- | ------- | -------- | ------- | -------------------------------------- |
| `--yes`, `-y` | boolean | no       | False   | Run without asking first what it runs. |

<a id="subcommand-check-document-doc"></a>

#### `calkit check document|doc`

Check documents (every check if none given).

Usage:

```text
calkit check document|doc COMMAND [ARGS]...
```

| Command                                           | Description                                                |
| ------------------------------------------------- | ---------------------------------------------------------- |
| [`values`](#subcommand-check-document-doc-values) | Check that every value in a document has a defined origin. |

<a id="subcommand-check-document-doc-values"></a>

##### `calkit check document|doc values`

Check that every value in a document has a defined origin.

A value has one if the document reads it, with \ckvalue from a file, e.g., a pipeline output or a config file with a setting, or with \ckrefval from a reference. This finds the numbers typed into a LaTeX document, and the files it inputs, instead, and fails if there are any that aren't marked with a '% calkit: ignore' comment on their line.

Each is matched to the values in the JSON, YAML, and TOML files the pipeline writes, including those notebook stages save from their cells, to say what it could be read from. One a pipeline value only nearly rounds to, e.g., 235 where the pipeline says 235.85, is a likely mismatch. One that only a notebook's printed output has is shown with its cell, whose variable can be saved.

Comments, the preamble but for an abstract, citations, cross-references, options, years, days of a month, names, e.g., GPT-4, and numbers naming, e.g., a figure or section, are skipped.

'calkit fix document values' is the same as using --fix.

Usage:

```text
calkit check document|doc values [OPTIONS] [PATH]
```

Arguments:

| Argument | Type | Required | Default | Description                                                                                                                                                               |
| -------- | ---- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `path`   | str  | no       |         | Document to check: its LaTeX source, or a PDF a pipeline stage builds from one. Defaults to every LaTeX document that's a publication or built by a stage in calkit.yaml. |

Options:

| Option                    | Type    | Required | Default | Description                                                                                                                                   |
| ------------------------- | ------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `--wdir`                  | str     | no       | .       | Project working directory.                                                                                                                    |
| `--json`                  | boolean | no       | False   | Output the report as JSON.                                                                                                                    |
| `--fix`                   | boolean | no       | False   | In a terminal, go through each typed value, choosing a \ckvalue to replace it with or marking it to ignore. Otherwise, replace clear matches. |
| `--ignore-small-integers` | boolean | no       | False   | Skip integers from 1 to 9.                                                                                                                    |
| `--ignore-math-integers`  | boolean | no       | False   | Skip integers in LaTeX math mode.                                                                                                             |

<a id="command-group-fix"></a>

### `calkit fix`

Fix things.

| Command                                              | Description                                                        |
| ---------------------------------------------------- | ------------------------------------------------------------------ |
| [`merge-conflicts`](#subcommand-fix-merge-conflicts) | Resolve merge conflicts in dvc.lock and stage run records.         |
| [`storage`](#subcommand-fix-storage)                 | Move paths to where they're declared to be stored (Git or DVC).    |
| [`line-endings`](#subcommand-fix-line-endings)       | Check text files out with the same line endings on every platform. |
| [`document\|doc`](#subcommand-fix-document-doc)      | Fix documents.                                                     |

<a id="subcommand-fix-merge-conflicts"></a>

#### `calkit fix merge-conflicts`

Resolve merge conflicts in dvc.lock and stage run records.

Each stage is merged whole. A stage changed on one side takes that side, and one changed on both needs a choice, which also decides its run record and Git-tracked outputs. Stages are named as in 'calkit check stage-runs', e.g., 'sub/dvc.yaml:stage' for a subproject's.

Usage:

```text
calkit fix merge-conflicts [OPTIONS]
```

Options:

| Option           | Type      | Required | Default | Description                                                                  |
| ---------------- | --------- | -------- | ------- | ---------------------------------------------------------------------------- |
| `--ours`, `-o`   | list[str] | no       |         | Keep our side of this stage (repeatable).                                    |
| `--theirs`, `-t` | list[str] | no       |         | Keep their side of this stage (repeatable).                                  |
| `--rerun`, `-r`  | list[str] | no       |         | Keep neither side of this stage, so it reruns (repeatable).                  |
| `--prefer`       | str       | no       |         | Choice for every other stage changed on both sides (ours, theirs, or rerun). |

<a id="subcommand-fix-storage"></a>

#### `calkit fix storage`

Move paths to where they're declared to be stored (Git or DVC).

Same as 'calkit check storage --fix'.

Usage:

```text
calkit fix storage
```

<a id="subcommand-fix-line-endings"></a>

#### `calkit fix line-endings`

Check text files out with the same line endings on every platform.

Puts rules first in .gitattributes that check text files out with LF everywhere, including Windows, whose Git converts them to CRLF by default, so the files the pipeline hashes match across machines. Then rewrites any file in this checkout whose line endings don't match, e.g., on Windows, keeping uncommitted changes. No committed file changes, so there's nothing to renormalize; commit .gitattributes afterwards.

Submodules that don't pin their own line endings are set to check their files out as committed, in this clone only.

Usage:

```text
calkit fix line-endings
```

<a id="subcommand-fix-document-doc"></a>

#### `calkit fix document|doc`

Fix documents.

Usage:

```text
calkit fix document|doc COMMAND [ARGS]...
```

| Command                                         | Description                                         |
| ----------------------------------------------- | --------------------------------------------------- |
| [`values`](#subcommand-fix-document-doc-values) | Give values typed into a document a defined origin. |

<a id="subcommand-fix-document-doc-values"></a>

##### `calkit fix document|doc values`

Give values typed into a document a defined origin.

Same as 'calkit check document values --fix'.

Usage:

```text
calkit fix document|doc values [OPTIONS] [PATH]
```

Arguments:

| Argument | Type | Required | Default | Description                                                                                                                                                             |
| -------- | ---- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `path`   | str  | no       |         | Document to fix: its LaTeX source, or a PDF a pipeline stage builds from one. Defaults to every LaTeX document that's a publication or built by a stage in calkit.yaml. |

Options:

| Option                    | Type    | Required | Default | Description                       |
| ------------------------- | ------- | -------- | ------- | --------------------------------- |
| `--wdir`                  | str     | no       | .       | Project working directory.        |
| `--ignore-small-integers` | boolean | no       | False   | Skip integers from 1 to 9.        |
| `--ignore-math-integers`  | boolean | no       | False   | Skip integers in LaTeX math mode. |

<a id="command-group-latex-tex"></a>

### `calkit latex|tex`

Work with LaTeX.

| Command                                                  | Description                                                            |
| -------------------------------------------------------- | ---------------------------------------------------------------------- |
| [`from-json`](#subcommand-latex-tex-from-json)           | Convert a JSON file to LaTeX.                                          |
| [`from-questions`](#subcommand-latex-tex-from-questions) | Write the project's questions and answers as a LaTeX command.          |
| [`from-markdown`](#subcommand-latex-tex-from-markdown)   | Build a Markdown file into a PDF with pandoc and LaTeX.                |
| [`map-components`](#subcommand-latex-tex-map-components) | Map in components a LaTeX document includes with `\ck*` commands.      |
| [`warm-cache`](#subcommand-latex-tex-warm-cache)         | Download TeX Live's base packages and build its formats ahead of time. |
| [`build`](#subcommand-latex-tex-build)                   | Build a PDF of a LaTeX document with latexmk.                          |
| [`diff`](#subcommand-latex-tex-diff)                     | Build a PDF showing what changed in a LaTeX document.                  |
| [`to-docx`](#subcommand-latex-tex-to-docx)               | Export a Word copy of a LaTeX document for review.                     |
| [`merge-docx`](#subcommand-latex-tex-merge-docx)         | Merge a reviewed Word document back into the LaTeX source.             |

<a id="subcommand-latex-tex-from-json"></a>

#### `calkit latex|tex from-json`

Convert a JSON file to LaTeX.

This is useful for referencing calculated values in LaTeX documents.

Usage:

```text
calkit latex|tex from-json [OPTIONS] INPUT-FPATHS...
```

Arguments:

| Argument       | Type      | Required | Default | Description              |
| -------------- | --------- | -------- | ------- | ------------------------ |
| `input_fpaths` | list[str] | yes      |         | Input JSON file path(s). |

Options:

| Option            | Type      | Required | Default | Description                                                                                                                     |
| ----------------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `--output`, `-o`  | list[str] | yes      |         | Output LaTeX file path(s).                                                                                                      |
| `--command`       | str       | no       |         | Command name to use in LaTeX output.                                                                                            |
| `--key`           | list[str] | no       |         | Key to expose, dotted to reach into nested output, e.g., 'cases.a.cp'. Repeatable. Without any, every top-level key is exposed. |
| `--format`        | list[str] | no       |         | Value to add, as NAME=FORMAT, e.g., 'pct={a:.1%}'. Repeatable.                                                                  |
| `--format-base64` | list[str] | no       |         | Like --format, with FORMAT base64-encoded, for one a shell would change, e.g., with '$'. Repeatable.                            |
| `--format-json`   | str       | no       |         | Additional JSON input to use for formatting. Can be used to add extra keys with simple expressions, etc.                        |

<a id="subcommand-latex-tex-from-questions"></a>

#### `calkit latex|tex from-questions`

Write the project's questions and answers as a LaTeX command.

Each question's text, hypothesis, answer, and notes are rendered from their evidence and exposed as, e.g., `\questions[staging.answer]`, keyed by the question's `name` or its 1-based position.

Usage:

```text
calkit latex|tex from-questions [OPTIONS]
```

Options:

| Option           | Type      | Required | Default   | Description                          |
| ---------------- | --------- | -------- | --------- | ------------------------------------ |
| `--output`, `-o` | list[str] | yes      |           | Output LaTeX file path(s).           |
| `--command`      | str       | no       | questions | Command name to use in LaTeX output. |

<a id="subcommand-latex-tex-from-markdown"></a>

#### `calkit latex|tex from-markdown`

Build a Markdown file into a PDF with pandoc and LaTeX.

Includes are filled from the files they name and value markers from their results files, which keeps the Markdown itself current too, and each value links to the question on the project's hub whose evidence cites it. The template gets the Calkit version and the project's URL as the `calkit-version`, `project-url`, and `project` variables.

Usage:

```text
calkit latex|tex from-markdown [OPTIONS] MD-PATH
```

Arguments:

| Argument  | Type | Required | Default | Description                 |
| --------- | ---- | -------- | ------- | --------------------------- |
| `md_path` | str  | yes      |         | The Markdown file to build. |

Options:

| Option                         | Type      | Required | Default | Description                                                                                        |
| ------------------------------ | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------- |
| `--output`, `-o`               | list[str] | yes      |         | Where to write the PDF, or the LaTeX with a .tex extension; can be given more than once.           |
| `--environment`, `-e`          | str       | no       |         | Environment to run pandoc and LaTeX in, e.g., one using Calkit's LaTeX image, which includes both. |
| `--template`                   | str       | no       |         | Pandoc template.                                                                                   |
| `--filter`                     | list[str] | no       |         | Pandoc Lua filter; can be given more than once.                                                    |
| `--pandoc-arg`                 | list[str] | no       |         | Another argument for pandoc; can be given more than once.                                          |
| `--no-check`, `--no-env-check` | boolean   | no       | False   | Don't check the environment first.                                                                 |
| `--verbose`, `-v`              | boolean   | no       | False   | Print commands.                                                                                    |

<a id="subcommand-latex-tex-map-components"></a>

#### `calkit latex|tex map-components`

Map in components a LaTeX document includes with `\ck*` commands.

Usage:

```text
calkit latex|tex map-components TEX-FILE
```

Arguments:

| Argument   | Type | Required | Default | Description                            |
| ---------- | ---- | -------- | ------- | -------------------------------------- |
| `tex_file` | str  | yes      |         | The .tex file whose components to map. |

<a id="subcommand-latex-tex-warm-cache"></a>

#### `calkit latex|tex warm-cache`

Download TeX Live's base packages and build its formats ahead of time.

For a machine or image without a project yet, e.g., a dev container, so a TeX Live environment's first build doesn't have to.

Usage:

```text
calkit latex|tex warm-cache [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description                                         |
| ----------------- | ------- | -------- | ------- | --------------------------------------------------- |
| `--release`       | int     | no       |         | TeX Live release, e.g., 2025; defaults to Calkit's. |
| `--verbose`, `-v` | boolean | no       | False   | Print verbose output.                               |

<a id="subcommand-latex-tex-build"></a>

#### `calkit latex|tex build`

Build a PDF of a LaTeX document with latexmk.

A document a pipeline stage builds is built as that stage does, i.e., in its environment, with its options, and from its working directory, unless an environment, latexmkrc, or output or aux directory is given. Otherwise, if no environment is given, latexmk runs with TeX installed on this machine if available, or else in a TeX Live Docker container.

Usage:

```text
calkit latex|tex build [OPTIONS] TEX-FILE
```

Arguments:

| Argument   | Type | Required | Default | Description               |
| ---------- | ---- | -------- | ------- | ------------------------- |
| `tex_file` | str  | yes      |         | The .tex file to compile. |

Options:

| Option                         | Type      | Required | Default | Description                                                                                      |
| ------------------------------ | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------ |
| `--env`, `-e`                  | str       | no       |         | Environment in which to run latexmk, if applicable.                                              |
| `--no-check`, `--no-env-check` | boolean   | no       | False   | Don't check the environment is valid before running latexmk.                                     |
| `--latexmk-rc`, `-r`           | str       | no       |         | Path to a latexmkrc file to use for compilation.                                                 |
| `--output-dir`                 | str       | no       |         | Directory for the compiled PDF, relative to the current directory. Passed to latexmk as -outdir. |
| `--aux-dir`                    | str       | no       |         | Directory for auxiliary files, relative to the current directory. Passed to latexmk as -auxdir.  |
| `--latexmk-arg`                | list[str] | no       |         | Extra argument to pass through to latexmk. Repeat the option to pass more than one.              |
| `--no-synctex`                 | boolean   | no       | False   | Don't generate synctex file for source-to-pdf mapping.                                           |
| `--force`, `-f`                | boolean   | no       | False   | Force latexmk to recompile all files, even if they are up to date.                               |
| `--verbose`, `-v`              | boolean   | no       | False   | Print verbose output.                                                                            |

<a id="subcommand-latex-tex-diff"></a>

#### `calkit latex|tex diff`

Build a PDF showing what changed in a LaTeX document.

Two revisions that turn out to be the same is a result rather than an error: the marked-up document comes out unmarked, which is what "this branch hasn't changed the paper" looks like. A pipeline shouldn't fail depending on which branch it runs from.

Marks up one revision of a document against another with latexdiff, so additions and deletions are visible where they happen rather than as a list of files that changed. A `.dvc` pointer in a pull request says a paper was rebuilt; this says what it now reads.

With the default `--to`, the newer side is the working tree, so the marked-up document is built with the current figures and bibliography and what's marked is what changed in the text.

A revision's DVC-tracked inputs, e.g., figures and tables a pipeline generates, are fetched as they were at that revision, so each side of the comparison shows its own.

Usage:

```text
calkit latex|tex diff [OPTIONS] TEX-FILE
```

Arguments:

| Argument   | Type | Required | Default | Description               |
| ---------- | ---- | -------- | ------- | ------------------------- |
| `tex_file` | str  | yes      |         | The .tex file to compare. |

Options:

| Option                         | Type      | Required | Default | Description                                                                                                                                                                                                           |
| ------------------------------ | --------- | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--from`                       | str       | no       |         | Older revision, whose removed text is struck through. Defaults to the merge base with the default branch.                                                                                                             |
| `--to`                         | str       | no       |         | Newer revision, whose additions are marked. Defaults to the working tree.                                                                                                                                             |
| `--env`, `-e`                  | str       | no       |         | Environment in which to run latexdiff and latexmk.                                                                                                                                                                    |
| `--output`, `-o`               | str       | no       |         | Where to write the diff PDF. Defaults to a path under .calkit/latex-diffs, keeping it with the project's other derived files.                                                                                         |
| `--output-dir`                 | str       | no       |         | Directory to write the diff into, keeping the document's own path inside it. Lets a pipeline name the location after the revisions as written while passing resolved commits to --from and --to.                      |
| `--latexmk-rc`, `-r`           | str       | no       |         | Path to a latexmkrc file to build the marked-up document with.                                                                                                                                                        |
| `--latexmk-arg`                | list[str] | no       |         | Extra argument to pass through to latexmk. Repeat the option to pass more than one.                                                                                                                                   |
| `--latexdiff-arg`              | list[str] | no       |         | Extra argument to pass through to latexdiff, e.g., '--type=CFONT'. Changed figures are shown old and new by default; pass '--graphics-markup=new-only' to show only the new. Repeat the option to pass more than one. |
| `--input`                      | list[str] | no       |         | File or directory the document reads. Anything in it tracked with DVC is fetched as it was at each revision. Defaults to the inputs detected in the document. Repeat the option to pass more than one.                |
| `--force`, `-f`                | boolean   | no       | False   | Rebuild even if nothing the diff depends on has changed since it was last built.                                                                                                                                      |
| `--keep-tex`                   | boolean   | no       | False   | Keep the old, new, and diff .tex files beside the diff PDF for inspection, e.g., .calkit/latex-diffs/v1/paper/main-old.tex.                                                                                           |
| `--filter-script`              | str       | no       |         | Python script to pipe the marked-up document through before it's built, e.g., to drop changes that don't change the rendered text. It reads the document on stdin and writes the result to stdout.                    |
| `--filter-env`                 | str       | no       |         | Environment to run the filter script in. Defaults to Calkit's own Python.                                                                                                                                             |
| `--filter-arg`                 | list[str] | no       |         | Argument to pass to the filter script. Repeat the option to pass more than one.                                                                                                                                       |
| `--no-check`, `--no-env-check` | boolean   | no       | False   | Don't check the environment is valid before running.                                                                                                                                                                  |
| `--verbose`, `-v`              | boolean   | no       | False   | Print verbose output.                                                                                                                                                                                                 |

<a id="subcommand-latex-tex-to-docx"></a>

#### `calkit latex|tex to-docx`

Export a Word copy of a LaTeX document for review.

Uses Word's own PDF import where Word is installed, so the copy looks like the PDF, else TeX4ht and LibreOffice. Then records inside the file which source line each paragraph came from and the text as sent, so `merge-docx` can bring edits and comments back.

Usage:

```text
calkit latex|tex to-docx [OPTIONS] PDF-PATH
```

Arguments:

| Argument   | Type | Required | Default | Description             |
| ---------- | ---- | -------- | ------- | ----------------------- |
| `pdf_path` | str  | yes      |         | Compiled PDF to export. |

Options:

| Option           | Type    | Required | Default | Description                                                                                                                                                                                                                                                                                                                          |
| ---------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `--source`       | str     | no       |         | Main .tex file. Defaults to the pipeline stage's target, else the .tex next to the PDF.                                                                                                                                                                                                                                              |
| `--output`, `-o` | str     | no       |         | Where to write the .docx. Defaults to <pdf>-for-review.docx.                                                                                                                                                                                                                                                                         |
| `--comment-only` | boolean | no       | False   | Lock the document to comments.                                                                                                                                                                                                                                                                                                       |
| `--force`, `-f`  | boolean | no       | False   | Overwrite an existing export.                                                                                                                                                                                                                                                                                                        |
| `--engine`       | str     | no       |         | What makes the Word copy: 'word', which imports the compiled PDF so the copy looks like it, 'libreoffice', which converts the source with TeX4ht's make4ht and then LibreOffice, or 'pandoc', experimental, which converts the source with Pandoc, with numbers and citations from the build. Defaults to Word where it's installed. |
| `--log`, `-l`    | boolean | no       | False   | Also keep the export record in the project, under .calkit/latex/docx-exports, rather than only on this machine.                                                                                                                                                                                                                      |

<a id="subcommand-latex-tex-merge-docx"></a>

#### `calkit latex|tex merge-docx`

Merge a reviewed Word document back into the LaTeX source.

Accepted changes are applied. Tracked changes not yet accepted or rejected, and edits that no longer fit the source, are left alone with a warning: deal with them in Word and merge again. Comments become comment blocks above the paragraph; threads resolved in Word are marked resolved.

Usage:

```text
calkit latex|tex merge-docx [OPTIONS] DOCX-PATH
```

Arguments:

| Argument    | Type | Required | Default | Description              |
| ----------- | ---- | -------- | ------- | ------------------------ |
| `docx_path` | str  | yes      |         | Reviewed .docx to merge. |

Options:

| Option          | Type    | Required | Default | Description                                                                                                   |
| --------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------- |
| `--no-comments` | boolean | no       | False   | Don't write comments to the .tex.                                                                             |
| `--log`, `-l`   | boolean | no       | False   | Also keep the merge record in the project, under .calkit/latex/docx-merges, rather than only on this machine. |

<a id="command-group-quarto"></a>

### `calkit quarto`

Work with Quarto.

| Command                                       | Description                                                   |
| --------------------------------------------- | ------------------------------------------------------------- |
| [`render`](#subcommand-quarto-render)         | Render a Quarto document in an environment.                   |
| [`to-docx`](#subcommand-quarto-to-docx)       | Export a Word copy of a Quarto document for review.           |
| [`merge-docx`](#subcommand-quarto-merge-docx) | Merge a reviewed Word document back into the Quarto source.   |
| [`merge-pptx`](#subcommand-quarto-merge-pptx) | Merge a reviewed PowerPoint deck back into the Quarto source. |

<a id="subcommand-quarto-render"></a>

#### `calkit quarto render`

Render a Quarto document in an environment.

Quarto has to come from the environment, so every machine renders with the same version, unless the project lists 'quarto' as a requirement or the environment is `_system`, i.e., this machine. If no environment or format is given and a pipeline `quarto` stage renders the document, its environment, format, arguments, and working directory are used. The values the document shows with the 'ckvalue' shortcode are checked first, where they and the figures, tables, and files it shows with 'ckfigure', 'cktable', and 'ckinclude' came from is worked out, and the Quarto extension that shows them is written.

Usage:

```text
calkit quarto render [OPTIONS] TARGET-PATH [QUARTO-ARGS...]
```

Arguments:

| Argument      | Type      | Required | Default | Description                                                            |
| ------------- | --------- | -------- | ------- | ---------------------------------------------------------------------- |
| `target_path` | str       | yes      |         | Path to the Quarto document to render.                                 |
| `quarto_args` | list[str] | no       |         | Extra arguments for 'quarto render', after '--', e.g., '-- --execute'. |

Options:

| Option                   | Type    | Required | Default | Description                                                                                                                                                                   |
| ------------------------ | ------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--environment`, `-e`    | str     | no       |         | Environment to render in, which should provide Quarto, or `_system` for Quarto installed on this machine. Defaults to the environment of the document's quarto stage, if any. |
| `--allow-machine-quarto` | boolean | no       | False   | Allow Quarto installed on this machine rather than in the environment, e.g., for a stage listing it as a requirement.                                                         |
| `--to`                   | str     | no       |         | Output format, passed to 'quarto render'.                                                                                                                                     |
| `--no-check`             | boolean | no       | False   | Don't check the environment is valid before rendering.                                                                                                                        |

<a id="subcommand-quarto-to-docx"></a>

#### `calkit quarto to-docx`

Export a Word copy of a Quarto document for review.

Runs the document's pipeline stage first, so what it shows is up to date, then renders it to Word and records inside the file which source line each paragraph came from and the text as sent, so `merge-docx` can bring edits and comments back.

Usage:

```text
calkit quarto to-docx [OPTIONS] TARGET-PATH
```

Arguments:

| Argument      | Type | Required | Default | Description                            |
| ------------- | ---- | -------- | ------- | -------------------------------------- |
| `target_path` | str  | yes      |         | Path to the Quarto document to export. |

Options:

| Option                | Type    | Required | Default | Description                                                                                                                                      |
| --------------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `--output`, `-o`      | str     | no       |         | Where to write the .docx. Defaults to <doc>-for-review.docx.                                                                                     |
| `--environment`, `-e` | str     | no       |         | Environment to render in, or `_system` for Quarto installed on this machine. Defaults to the environment of the document's quarto stage, if any. |
| `--comment-only`      | boolean | no       | False   | Lock the document to comments.                                                                                                                   |
| `--force`, `-f`       | boolean | no       | False   | Overwrite an existing export.                                                                                                                    |
| `--log`, `-l`         | boolean | no       | False   | Also keep the export record in the project, under .calkit/quarto/docx-exports, rather than only on this machine.                                 |

<a id="subcommand-quarto-merge-docx"></a>

#### `calkit quarto merge-docx`

Merge a reviewed Word document back into the Quarto source.

The document can be from `to-docx`, or one a quarto stage or 'calkit quarto render' made. Accepted changes are applied. Tracked changes not yet accepted or rejected, and edits to what isn't typed in the source, e.g., values, citations, and what code prints, are left alone with a warning. Comments become comment threads in the document.

Usage:

```text
calkit quarto merge-docx [OPTIONS] DOCX-PATH
```

Arguments:

| Argument    | Type | Required | Default | Description              |
| ----------- | ---- | -------- | ------- | ------------------------ |
| `docx_path` | str  | yes      |         | Reviewed .docx to merge. |

Options:

| Option          | Type    | Required | Default | Description                                                                                                    |
| --------------- | ------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------- |
| `--no-comments` | boolean | no       | False   | Don't write comments to the .qmd.                                                                              |
| `--log`, `-l`   | boolean | no       | False   | Also keep the merge record in the project, under .calkit/quarto/docx-merges, rather than only on this machine. |

<a id="subcommand-quarto-merge-pptx"></a>

#### `calkit quarto merge-pptx`

Merge a reviewed PowerPoint deck back into the Quarto source.

The deck has to be one a quarto stage or 'calkit quarto render' made. Changes to slides' text, tables, equations, and speaker notes are applied, and comments become comment threads in the document. PowerPoint doesn't track changes, so check them with 'git diff'. Edits to what isn't typed in the source, and slides added, removed, or reordered, are left alone with a warning.

Usage:

```text
calkit quarto merge-pptx [OPTIONS] PPTX-PATH
```

Arguments:

| Argument    | Type | Required | Default | Description              |
| ----------- | ---- | -------- | ------- | ------------------------ |
| `pptx_path` | str  | yes      |         | Reviewed .pptx to merge. |

Options:

| Option          | Type    | Required | Default | Description                                                                                                    |
| --------------- | ------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------- |
| `--no-comments` | boolean | no       | False   | Don't write comments to the .qmd.                                                                              |
| `--log`, `-l`   | boolean | no       | False   | Also keep the merge record in the project, under .calkit/quarto/docx-merges, rather than only on this machine. |

<a id="command-group-overleaf-ol"></a>

### `calkit overleaf|ol`

Interact with Overleaf.

| Command                                           | Description                                                                   |
| ------------------------------------------------- | ----------------------------------------------------------------------------- |
| [`login`](#subcommand-overleaf-ol-login)          | Sign in with a browser session to sync without Overleaf Premium.              |
| [`import`](#subcommand-overleaf-ol-import)        | Import a publication from an Overleaf project.                                |
| [`link`](#subcommand-overleaf-ol-link)            | Link a folder in the project to an Overleaf project, pushing its files there. |
| [`sync`](#subcommand-overleaf-ol-sync)            | Sync folders with Overleaf.                                                   |
| [`status\|st`](#subcommand-overleaf-ol-status-st) | Check the status of folders synced with Overleaf in a project.                |
| [`push`](#subcommand-overleaf-ol-push)            | Get the project's latest figures and text onto Overleaf.                      |
| [`pull`](#subcommand-overleaf-ol-pull)            | Bring collaborators' Overleaf writing back into the project.                  |

<a id="subcommand-overleaf-ol-login"></a>

#### `calkit overleaf|ol login`

Sign in with a browser session to sync without Overleaf Premium.

Without --session, Overleaf opens in the browser, and the Calkit browser extension connects the session there.

Usage:

```text
calkit overleaf|ol login [OPTIONS]
```

Options:

| Option      | Type    | Required | Default | Description                                                |
| ----------- | ------- | -------- | ------- | ---------------------------------------------------------- |
| `--session` | str     | no       |         | Value of the 'overleaf_session2' cookie from your browser. |
| `--hub`     | boolean | no       | False   | Also save session to Calkit hub, so it can sync there.     |

<a id="subcommand-overleaf-ol-import"></a>

#### `calkit overleaf|ol import`

Import a publication from an Overleaf project.

Usage:

```text
calkit overleaf|ol import [OPTIONS] SRC-URL DEST-DIR
```

Arguments:

| Argument   | Type | Required | Default | Description                                                                    |
| ---------- | ---- | -------- | ------- | ------------------------------------------------------------------------------ |
| `src_url`  | str  | yes      |         | Overleaf project URL, e.g., https://www.overleaf.com/project/6800005973cb2e35. |
| `dest_dir` | str  | yes      |         | Directory at which to save in the project, e.g., 'paper'.                      |

Options:

| Option                | Type      | Required | Default | Description                                                                                                                |
| --------------------- | --------- | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------- |
| `--title`, `-t`       | str       | no       |         | Title of the publication.                                                                                                  |
| `--target`, `-T`      | str       | no       |         | Target TeX file path inside Overleaf project.                                                                              |
| `--description`, `-d` | str       | no       |         | Description of the publication.                                                                                            |
| `--kind`              | str       | no       |         | What of the publication this is, e.g., 'journal-article'.                                                                  |
| `--push-path`, `-p`   | list[str] | no       |         | Paths to push to the Overleaf project, e.g., 'figures'. Note that these are relative to the publication working directory. |
| `--no-commit`         | boolean   | no       | False   | Do not commit changes to repo.                                                                                             |
| `--overwrite`, `-f`   | boolean   | no       | False   | Force adding the publication even if it already exists.                                                                    |
| `--push-only`, `-P`   | boolean   | no       | False   | Push local files to Overleaf without pulling. Useful when initializing a new Overleaf project from local files.            |

<a id="subcommand-overleaf-ol-link"></a>

#### `calkit overleaf|ol link`

Link a folder in the project to an Overleaf project, pushing its files there.

Like 'import --push-only', for a document that starts in the project. With --new, the Overleaf project is created first.

Usage:

```text
calkit overleaf|ol link [OPTIONS] FOLDER [PROJECT-URL]
```

Arguments:

| Argument      | Type | Required | Default | Description                                                                                     |
| ------------- | ---- | -------- | ------- | ----------------------------------------------------------------------------------------------- |
| `folder`      | str  | yes      |         | Folder in the project, e.g., 'paper'.                                                           |
| `project_url` | str  | no       |         | Overleaf project URL, e.g., https://www.overleaf.com/project/6800005973cb2e35. Omit with --new. |

Options:

| Option              | Type      | Required | Default | Description                                                    |
| ------------------- | --------- | -------- | ------- | -------------------------------------------------------------- |
| `--new`             | boolean   | no       | False   | Create Overleaf project to link.                               |
| `--name`, `-n`      | str       | no       |         | Name for new Overleaf project (default: title or folder).      |
| `--title`, `-t`     | str       | no       |         | Title, if the publication isn't in calkit.yaml yet.            |
| `--target`, `-T`    | str       | no       |         | Target TeX file in the folder.                                 |
| `--push-path`, `-p` | list[str] | no       |         | Paths in the folder to only push to Overleaf, e.g., 'figures'. |
| `--no-commit`       | boolean   | no       | False   | Do not commit changes to repo.                                 |

<a id="subcommand-overleaf-ol-sync"></a>

#### `calkit overleaf|ol sync`

Sync folders with Overleaf.

Local edits are committed first, and documents changed on either side are rebuilt and saved with the sync.

Usage:

```text
calkit overleaf|ol sync [OPTIONS] [PATHS...]
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                                                      |
| -------- | --------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------- |
| `paths`  | list[str] | no       |         | Paths to sync with Overleaf, e.g., 'paper/paper.pdf'. If not provided, all Overleaf publications will be synced. |

Options:

| Option              | Type    | Required | Default | Description                                                                                                                                                                                                                              |
| ------------------- | ------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--no-commit`       | boolean | no       | False   | Do not create a commit in the project repo for this sync. Changes pulled from Overleaf are still applied, but are left staged so you can review or commit them yourself. Changes are always committed and pushed to Overleaf regardless. |
| `--no-push`         | boolean | no       | False   | Do not push the changes to the main project remote. Changes will always be pushed to Overleaf.                                                                                                                                           |
| `--verbose`         | boolean | no       | False   | Enable verbose output.                                                                                                                                                                                                                   |
| `--resolve`, `-r`   | boolean | no       | False   | Mark merge conflicts as resolved before committing.                                                                                                                                                                                      |
| `--push-only`, `-P` | boolean | no       | False   | Only push local files to Overleaf without pulling from Overleaf. Useful when initializing a new Overleaf project from local files.                                                                                                       |
| `--allow-stale`     | boolean | no       | False   | Sync even if the pipeline is out-of-date, which can send stale figures or results to Overleaf.                                                                                                                                           |
| `--any-branch`      | boolean | no       | False   | Sync even if the current branch is missing commits from the default branch.                                                                                                                                                              |
| `--force`, `-f`     | boolean | no       | False   | Overwrite changes made on Overleaf to push-only paths, which the project is meant to be the source of truth for.                                                                                                                         |
| `--no-build`        | boolean | no       | False   | Only sync source files, without rebuilding documents changed on Overleaf.                                                                                                                                                                |
| `--upstream`        | boolean | no       | False   | When rebuilding, also run stages the build depends on.                                                                                                                                                                                   |
| `--no-pull`         | boolean | no       | False   | Don't pull new commits from the project remote first, e.g., from a sync on the hub.                                                                                                                                                      |

<a id="subcommand-overleaf-ol-status-st"></a>

#### `calkit overleaf|ol status|st`

Check the status of folders synced with Overleaf in a project.

Usage:

```text
calkit overleaf|ol status|st [OPTIONS] [PATHS...]
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                                     |
| -------- | --------- | -------- | ------- | ----------------------------------------------------------------------------------------------- |
| `paths`  | list[str] | no       |         | Paths synced with Overleaf, e.g., 'paper'. If not provided, all Overleaf syncs will be checked. |

Options:

| Option   | Type    | Required | Default | Description                                                                                                                                     |
| -------- | ------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| `--json` | boolean | no       | False   | Print what a sync of each folder would do as JSON, as the hub reports it, or an error with 'needs_login' when Overleaf credentials are missing. |

<a id="subcommand-overleaf-ol-push"></a>

#### `calkit overleaf|ol push`

Get the project's latest figures and text onto Overleaf.

Pulls the latest data, ensures the pipeline is up-to-date, then pushes to Overleaf without pulling anything back, so collaborators see current results before they write against them.

Usage:

```text
calkit overleaf|ol push [OPTIONS] [PATHS...]
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                                          |
| -------- | --------- | -------- | ------- | ---------------------------------------------------------------------------------------------------- |
| `paths`  | list[str] | no       |         | Paths to push to Overleaf, e.g., 'paper'. If not provided, all Overleaf publications will be pushed. |

Options:

| Option           | Type    | Required | Default | Description                                                                                                      |
| ---------------- | ------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------- |
| `--branch`, `-b` | str     | no       |         | Switch to (or create) this branch before pushing.                                                                |
| `--yes`, `-y`    | boolean | no       | False   | Answer yes to all prompts, e.g., to run non-interactively.                                                       |
| `--no-pull`      | boolean | no       | False   | Do not pull from Git and DVC beforehand.                                                                         |
| `--allow-stale`  | boolean | no       | False   | Push even if the pipeline is out-of-date.                                                                        |
| `--any-branch`   | boolean | no       | False   | Push even if the current branch is missing commits from the default branch.                                      |
| `--force`, `-f`  | boolean | no       | False   | Overwrite changes made on Overleaf to push-only paths, which the project is meant to be the source of truth for. |
| `--verbose`      | boolean | no       | False   | Enable verbose output.                                                                                           |

<a id="subcommand-overleaf-ol-pull"></a>

#### `calkit overleaf|ol pull`

Bring collaborators' Overleaf writing back into the project.

Syncs in both directions, since Overleaf needs current figures to be worth writing against, then rebuilds the document from whatever came back and saves it.

Usage:

```text
calkit overleaf|ol pull [OPTIONS] [PATHS...]
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                                            |
| -------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------------ |
| `paths`  | list[str] | no       |         | Paths to pull from Overleaf, e.g., 'paper'. If not provided, all Overleaf publications will be pulled. |

Options:

| Option           | Type    | Required | Default | Description                                                                                                                                 |
| ---------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `--branch`, `-b` | str     | no       |         | Switch to (or create) this branch before pulling. Useful when the default branch is protected, since pulling from Overleaf creates commits. |
| `--yes`, `-y`    | boolean | no       | False   | Answer yes to all prompts, e.g., to run non-interactively.                                                                                  |
| `--no-pull`      | boolean | no       | False   | Do not pull from Git and DVC beforehand.                                                                                                    |
| `--no-run`       | boolean | no       | False   | Do not run the pipeline after pulling.                                                                                                      |
| `--allow-stale`  | boolean | no       | False   | Pull even if the pipeline is out-of-date.                                                                                                   |
| `--any-branch`   | boolean | no       | False   | Pull even if the current branch is missing commits from the default branch.                                                                 |
| `--force`, `-f`  | boolean | no       | False   | Overwrite changes made on Overleaf to push-only paths, which the project is meant to be the source of truth for.                            |
| `--verbose`      | boolean | no       | False   | Enable verbose output.                                                                                                                      |

<a id="command-group-hub-cloud"></a>

### `calkit hub|cloud`

Interact with a Calkit hub.

| Command                                  | Description                                               |
| ---------------------------------------- | --------------------------------------------------------- |
| [`get`](#subcommand-hub-cloud-get)       | Get a resource from the hub API.                          |
| [`login`](#subcommand-hub-cloud-login)   | Log in to a Calkit hub.                                   |
| [`config`](#subcommand-hub-cloud-config) | Work with per-hub credentials (tokens).                   |
| [`link`](#subcommand-hub-cloud-link)     | Manage this machine's hub link, to work on it from a hub. |

<a id="subcommand-hub-cloud-get"></a>

#### `calkit hub|cloud get`

Get a resource from the hub API.

Usage:

```text
calkit hub|cloud get [OPTIONS] ENDPOINT
```

Arguments:

| Argument   | Type | Required | Default | Description  |
| ---------- | ---- | -------- | ------- | ------------ |
| `endpoint` | str  | yes      |         | API endpoint |

Options:

| Option  | Type | Required | Default | Description                                                                                                                              |
| ------- | ---- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| `--hub` | str  | no       |         | URL of the hub to target, e.g., https://staging.calkit.io. Defaults to the working directory project's hub, if declared, else calkit.io. |

<a id="subcommand-hub-cloud-login"></a>

#### `calkit hub|cloud login`

Log in to a Calkit hub.

First try a GET request to the /user endpoint to check if the user is already logged in. If not, perform OAuth device flow.

Usage:

```text
calkit hub|cloud login [OPTIONS]
```

Options:

| Option          | Type    | Required | Default | Description                                                                                                                              |
| --------------- | ------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| `--hub`         | str     | no       |         | URL of the hub to target, e.g., https://staging.calkit.io. Defaults to the working directory project's hub, if declared, else calkit.io. |
| `--force`, `-f` | boolean | no       | False   | Force logging in again even if already authenticated. Will store a new token in your local config.                                       |

<a id="subcommand-hub-cloud-config"></a>

#### `calkit hub|cloud config`

Work with per-hub credentials (tokens).

Usage:

```text
calkit hub|cloud config COMMAND [ARGS]...
```

| Command                                       | Description                                             |
| --------------------------------------------- | ------------------------------------------------------- |
| [`list`](#subcommand-hub-cloud-config-list)   | List per-hub credential keys.                           |
| [`set`](#subcommand-hub-cloud-config-set)     | Set a credential for the active or given hub.           |
| [`get`](#subcommand-hub-cloud-config-get)     | Get and print a credential for the active or given hub. |
| [`unset`](#subcommand-hub-cloud-config-unset) | Unset a credential for the active or given hub.         |

<a id="subcommand-hub-cloud-config-list"></a>

##### `calkit hub|cloud config list`

List per-hub credential keys.

Usage:

```text
calkit hub|cloud config list
```

<a id="subcommand-hub-cloud-config-set"></a>

##### `calkit hub|cloud config set`

Set a credential for the active or given hub.

Usage:

```text
calkit hub|cloud config set [OPTIONS] KEY VALUE
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `key`    | str  | yes      |         |             |
| `value`  | str  | yes      |         |             |

Options:

| Option  | Type | Required | Default | Description                                                                  |
| ------- | ---- | -------- | ------- | ---------------------------------------------------------------------------- |
| `--hub` | str  | no       |         | URL of the hub, e.g., https://staging.calkit.io. Defaults to the active hub. |

<a id="subcommand-hub-cloud-config-get"></a>

##### `calkit hub|cloud config get`

Get and print a credential for the active or given hub.

Usage:

```text
calkit hub|cloud config get [OPTIONS] KEY
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `key`    | str  | yes      |         |             |

Options:

| Option  | Type | Required | Default | Description                                                                  |
| ------- | ---- | -------- | ------- | ---------------------------------------------------------------------------- |
| `--hub` | str  | no       |         | URL of the hub, e.g., https://staging.calkit.io. Defaults to the active hub. |

<a id="subcommand-hub-cloud-config-unset"></a>

##### `calkit hub|cloud config unset`

Unset a credential for the active or given hub.

Usage:

```text
calkit hub|cloud config unset [OPTIONS] KEY
```

Arguments:

| Argument | Type | Required | Default | Description |
| -------- | ---- | -------- | ------- | ----------- |
| `key`    | str  | yes      |         |             |

Options:

| Option  | Type | Required | Default | Description                                                                  |
| ------- | ---- | -------- | ------- | ---------------------------------------------------------------------------- |
| `--hub` | str  | no       |         | URL of the hub, e.g., https://staging.calkit.io. Defaults to the active hub. |

<a id="subcommand-hub-cloud-link"></a>

#### `calkit hub|cloud link`

Manage this machine's hub link, to work on it from a hub.

Usage:

```text
calkit hub|cloud link COMMAND [ARGS]...
```

| Command                                                     | Description                                                                                     |
| ----------------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| [`install`](#subcommand-hub-cloud-link-install)             | Link this machine to a hub and run the hub link as a service.                                   |
| [`start`](#subcommand-hub-cloud-link-start)                 | Run the hub link in the foreground, e.g., inside tmux.                                          |
| [`status`](#subcommand-hub-cloud-link-status)               | Show this machine's hub links and their workspaces.                                             |
| [`stop`](#subcommand-hub-cloud-link-stop)                   | Stop the hub link's service until it's restarted, for every hub unless one is given.            |
| [`restart`](#subcommand-hub-cloud-link-restart)             | Restart the hub link's service, e.g., after updating Calkit, for every hub unless one is given. |
| [`logs`](#subcommand-hub-cloud-link-logs)                   | Show the hub link service's logs.                                                               |
| [`add-workspace`](#subcommand-hub-cloud-link-add-workspace) | Add a project as a workspace, e.g., one outside ~/calkit and ~/dev, or one on another hub.      |
| [`uninstall`](#subcommand-hub-cloud-link-uninstall)         | Revoke this machine on the hub and remove its hub link.                                         |

<a id="subcommand-hub-cloud-link-install"></a>

##### `calkit hub|cloud link install`

Link this machine to a hub and run the hub link as a service.

Usage:

```text
calkit hub|cloud link install [OPTIONS]
```

Options:

| Option         | Type    | Required | Default | Description                                                                                                                                                      |
| -------------- | ------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--hub`        | str     | no       |         | URL of the hub the hub link is for, e.g., https://calkit.io; a machine can have one per hub. Defaults to the only one here, or for linking, to your default hub. |
| `--login`      | boolean | no       | False   | Start at login, not at boot (boot requires sudo on macOS and Linux).                                                                                             |
| `--cron`       | boolean | no       | False   | Have cron start it when the hub asks rather than running it as a service, e.g., on a cluster's login node.                                                       |
| `--ssh`        | str     | no       |         | Link another machine over SSH, e.g., 'user@cluster.example.edu' or a host from ~/.ssh/config, installing Calkit there if needed.                                 |
| `--no-service` | boolean | no       | False   | Only register it, e.g., to run it with 'calkit hub link start' inside tmux on a cluster.                                                                         |

<a id="subcommand-hub-cloud-link-start"></a>

##### `calkit hub|cloud link start`

Run the hub link in the foreground, e.g., inside tmux.

Usage:

```text
calkit hub|cloud link start [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description                                                                                                                                                      |
| ----------------- | ------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--verbose`, `-v` | boolean | no       | False   | Log in more detail.                                                                                                                                              |
| `--hub`           | str     | no       |         | URL of the hub the hub link is for, e.g., https://calkit.io; a machine can have one per hub. Defaults to the only one here, or for linking, to your default hub. |

<a id="subcommand-hub-cloud-link-status"></a>

##### `calkit hub|cloud link status`

Show this machine's hub links and their workspaces.

Usage:

```text
calkit hub|cloud link status [OPTIONS]
```

Options:

| Option  | Type | Required | Default | Description                                                                                                                                                      |
| ------- | ---- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--hub` | str  | no       |         | URL of the hub the hub link is for, e.g., https://calkit.io; a machine can have one per hub. Defaults to the only one here, or for linking, to your default hub. |

<a id="subcommand-hub-cloud-link-stop"></a>

##### `calkit hub|cloud link stop`

Stop the hub link's service until it's restarted, for every hub unless one is given.

Usage:

```text
calkit hub|cloud link stop [OPTIONS]
```

Options:

| Option  | Type | Required | Default | Description                                                                                                                                                      |
| ------- | ---- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--hub` | str  | no       |         | URL of the hub the hub link is for, e.g., https://calkit.io; a machine can have one per hub. Defaults to the only one here, or for linking, to your default hub. |

<a id="subcommand-hub-cloud-link-restart"></a>

##### `calkit hub|cloud link restart`

Restart the hub link's service, e.g., after updating Calkit, for every hub unless one is given.

Usage:

```text
calkit hub|cloud link restart [OPTIONS]
```

Options:

| Option  | Type | Required | Default | Description                                                                                                                                                      |
| ------- | ---- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--hub` | str  | no       |         | URL of the hub the hub link is for, e.g., https://calkit.io; a machine can have one per hub. Defaults to the only one here, or for linking, to your default hub. |

<a id="subcommand-hub-cloud-link-logs"></a>

##### `calkit hub|cloud link logs`

Show the hub link service's logs.

Usage:

```text
calkit hub|cloud link logs [OPTIONS]
```

Options:

| Option           | Type    | Required | Default | Description                                                                                                                                                      |
| ---------------- | ------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--follow`, `-f` | boolean | no       | False   | Keep printing new lines.                                                                                                                                         |
| `--hub`          | str     | no       |         | URL of the hub the hub link is for, e.g., https://calkit.io; a machine can have one per hub. Defaults to the only one here, or for linking, to your default hub. |

<a id="subcommand-hub-cloud-link-add-workspace"></a>

##### `calkit hub|cloud link add-workspace`

Add a project as a workspace, e.g., one outside ~/calkit and ~/dev, or one on another hub.

Usage:

```text
calkit hub|cloud link add-workspace [OPTIONS] [PATH]
```

Arguments:

| Argument | Type | Required | Default | Description               |
| -------- | ---- | -------- | ------- | ------------------------- |
| `path`   | str  | no       | .       | Path to a Calkit project. |

Options:

| Option  | Type | Required | Default | Description                                                                                                                                                      |
| ------- | ---- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--hub` | str  | no       |         | URL of the hub the hub link is for, e.g., https://calkit.io; a machine can have one per hub. Defaults to the only one here, or for linking, to your default hub. |

<a id="subcommand-hub-cloud-link-uninstall"></a>

##### `calkit hub|cloud link uninstall`

Revoke this machine on the hub and remove its hub link.

Usage:

```text
calkit hub|cloud link uninstall [OPTIONS]
```

Options:

| Option  | Type | Required | Default | Description                                                                                                                                                      |
| ------- | ---- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--hub` | str  | no       |         | URL of the hub the hub link is for, e.g., https://calkit.io; a machine can have one per hub. Defaults to the only one here, or for linking, to your default hub. |

<a id="command-group-scheduler-sch"></a>

### `calkit scheduler|sch`

Work with a job scheduler (SLURM or PBS).

| Command                                         | Description                                                       |
| ----------------------------------------------- | ----------------------------------------------------------------- |
| [`batch`](#subcommand-scheduler-sch-batch)      | Submit a batch job through the scheduler associated with the env. |
| [`queue\|q`](#subcommand-scheduler-sch-queue-q) | List scheduler jobs submitted via Calkit (across SLURM and PBS).  |
| [`cancel`](#subcommand-scheduler-sch-cancel)    | Cancel scheduler jobs by their name in the project.               |
| [`logs`](#subcommand-scheduler-sch-logs)        | Get the logs for scheduler jobs by their name in the project.     |

<a id="subcommand-scheduler-sch-batch"></a>

#### `calkit scheduler|sch batch`

Submit a batch job through the scheduler associated with the env.

Duplicates are not allowed, so if one is already running or queued with the same name, we'll wait for it to finish. The only exception is if the dependencies have changed, in which case any queued or running jobs will be canceled and a new one submitted.

If the environment sets `max_concurrent_jobs`, submission waits until this project has fewer than that many jobs queued or running, so an iterated stage does not put all of its jobs into a shared cluster's queue at once.

Usage:

```text
calkit scheduler|sch batch [OPTIONS] TARGET [ARGS...]
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                  |
| -------- | --------- | -------- | ------- | ---------------------------------------------------------------------------- |
| `target` | str       | yes      |         | The target to run. This can be a shell script or an executable.              |
| `args`   | list[str] | no       |         | Arguments for the target command, passed to the job script after the target. |

Options:

| Option                  | Type                           | Required | Default | Description                                                                                                                                                                                                                                                                             |
| ----------------------- | ------------------------------ | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--name`, `-n`          | str                            | yes      |         | Job name.                                                                                                                                                                                                                                                                               |
| `--environment`, `-e`   | str                            | yes      |         | Calkit (scheduler) environment to use for the job.                                                                                                                                                                                                                                      |
| `--dep`, `-d`           | list[str]                      | no       |         | Additional dependencies to track, which if changed signify a job is invalid.                                                                                                                                                                                                            |
| `--out`, `-o`           | list[str]                      | no       |         | Non-persistent output files or directories produced by the job, which will be deleted before submitting a new job.                                                                                                                                                                      |
| `--option`, `-s`        | list[str]                      | no       |         | Additional options to pass to the scheduler submit command (no spaces allowed).                                                                                                                                                                                                         |
| `--setup`               | list[str]                      | no       |         | Shell setup command to run before launching the target (repeat for multiple commands).                                                                                                                                                                                                  |
| `--setup-file`          | str                            | no       |         | Path to a JSON list of setup commands, used instead of --setup, since a path survives cmd.exe and a POSIX shell alike, and quoted commands don't.                                                                                                                                       |
| `--log-path`            | str                            | no       |         | Output log path.                                                                                                                                                                                                                                                                        |
| `--command`             | boolean                        | no       |         | Whether the target is a command instead of a script.                                                                                                                                                                                                                                    |
| `--env-default-options` | choice(ignore, replace, merge) | no       | replace | How to apply the environment's default scheduler options: 'replace' (default) uses env defaults only when no options were provided here; 'merge' prepends env defaults (the scheduler's last-occurrence wins, so explicit options still override); 'ignore' never applies env defaults. |
| `--env-default-setup`   | choice(ignore, replace, merge) | no       | replace | How to apply the environment's default setup commands: 'replace' (default) uses env defaults only when no setup commands were provided here; 'merge' prepends env defaults; 'ignore' never applies env defaults.                                                                        |

<a id="subcommand-scheduler-sch-queue-q"></a>

#### `calkit scheduler|sch queue|q`

List scheduler jobs submitted via Calkit (across SLURM and PBS).

Includes interactive jobs, e.g., Jupyter servers for notebooks.

Usage:

```text
calkit scheduler|sch queue|q
```

<a id="subcommand-scheduler-sch-cancel"></a>

#### `calkit scheduler|sch cancel`

Cancel scheduler jobs by their name in the project.

Usage:

```text
calkit scheduler|sch cancel NAMES...
```

Arguments:

| Argument | Type      | Required | Default | Description              |
| -------- | --------- | -------- | ------- | ------------------------ |
| `names`  | list[str] | yes      |         | Names of jobs to cancel. |

<a id="subcommand-scheduler-sch-logs"></a>

#### `calkit scheduler|sch logs`

Get the logs for scheduler jobs by their name in the project.

If no names are given, every tracked job's log is shown.

Usage:

```text
calkit scheduler|sch logs [OPTIONS] [NAMES...]
```

Arguments:

| Argument | Type      | Required | Default | Description                        |
| -------- | --------- | -------- | ------- | ---------------------------------- |
| `names`  | list[str] | no       |         | Names of the jobs to get logs for. |

Options:

| Option           | Type    | Required | Default | Description                         |
| ---------------- | ------- | -------- | ------- | ----------------------------------- |
| `--follow`, `-f` | boolean | no       | False   | Follow the log output like tail -f. |

<a id="command-group-sync"></a>

### `calkit sync`

Sync with external systems.

| Command                                 | Description                                                                                                           |
| --------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| [`git`](#subcommand-sync-git)           | Sync the Git repository by pulling and then pushing.                                                                  |
| [`dvc`](#subcommand-sync-dvc)           | Sync the DVC repository by pulling and then pushing.                                                                  |
| [`all`](#subcommand-sync-all)           | Sync everything that can be edited in more than one place, as 'calkit sync' does on its own, or only the paths given. |
| [`import`](#subcommand-sync-import)     | Pull an imported file from where it came from.                                                                        |
| [`overleaf`](#subcommand-sync-overleaf) | Sync folders with Overleaf.                                                                                           |

<a id="subcommand-sync-git"></a>

#### `calkit sync git`

Sync the Git repository by pulling and then pushing.

Usage:

```text
calkit sync git [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description |
| ----------------- | ------- | -------- | ------- | ----------- |
| `--no-check-auth` | boolean | no       | False   |             |

<a id="subcommand-sync-dvc"></a>

#### `calkit sync dvc`

Sync the DVC repository by pulling and then pushing.

Usage:

```text
calkit sync dvc [OPTIONS]
```

Options:

| Option            | Type    | Required | Default | Description |
| ----------------- | ------- | -------- | ------- | ----------- |
| `--no-check-auth` | boolean | no       | False   |             |

<a id="subcommand-sync-all"></a>

#### `calkit sync all`

Sync everything that can be edited in more than one place, as 'calkit sync' does on its own, or only the paths given.

Commits edits to synced files, pulls from Git and DVC, merges in edits made in Google Docs and Overleaf and sends the project's, then pushes to Git and DVC. What isn't set up is skipped. Results aren't updated, so a document that shows out-of-date ones isn't sent, but a paper changed on Overleaf is rebuilt. Imports aren't updated.

Usage:

```text
calkit sync all [OPTIONS] [PATHS...]
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                                       |
| -------- | --------- | -------- | ------- | ------------------------------------------------------------------------------------------------- |
| `paths`  | list[str] | no       |         | Files or folders to sync, from 'syncs' or 'overleaf_sync' in calkit.yaml. Defaults to everything. |

Options:

| Option          | Type    | Required | Default | Description                                                                           |
| --------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------------- |
| `--no-commit`   | boolean | no       | False   | Don't commit edits, or pull or push the project.                                      |
| `--allow-stale` | boolean | no       | False   | Send documents even if they show out-of-date results.                                 |
| `--any-branch`  | boolean | no       | False   | Sync documents even if the current branch is missing commits from the default branch. |

<a id="subcommand-sync-import"></a>

#### `calkit sync import`

Pull an imported file from where it came from.

For a Git source this takes the latest on whatever the entry follows, which is its 'ref' if it names one and the repo's default branch otherwise, and records the commit it lands on. '--git-ref' changes what it follows, from then on and not just this once, so switching to a tag pins the import to that tag rather than quietly reverting to the default branch next time.

This is a one-way copy from the source, not a merge. An import records that a file came from somewhere else, so a local edit that survived a refresh would make the entry a lie about what is on disk -- but losing that edit silently would be worse, so a file that differs from what was last fetched is reported and left alone until '--force' says otherwise. The checksum recorded in '.calkit/imports.json' is what makes the edit visible.

What the fetch resolves to -- the commit, the checksum, the time -- is written to '.calkit/imports.json' rather than to 'calkit.yaml', which keeps only what a person declared. To pin an import, write the commit hash as its 'ref'. An entry written before that split carries its 'git_rev' in 'calkit.yaml'; refreshing it moves that across, so nothing has to be migrated by hand.

With '--all', every imported object is refreshed instead, whichever list it was recorded in, and they are committed together. One that can't be refreshed in place -- a dataset tracked by DVC, or a record named only by a DOI -- is reported and skipped rather than stopping the rest, and so is one whose source can't be reached, since a repo being down shouldn't leave every other import stale. Naming a single object that can't be refreshed is still an error, since that is what was asked for. With '--all' the command exits non-zero if anything was skipped.

Only imported paths for now, since that is the only kind of object an import records. An imported environment has no path of its own, so when 'calkit import environment' is finished this is where refreshing it belongs.

Usage:

```text
calkit sync import [OPTIONS] [PATH]
```

Arguments:

| Argument | Type | Required | Default | Description                                              |
| -------- | ---- | -------- | ------- | -------------------------------------------------------- |
| `path`   | str  | no       |         | Path of the imported object to refresh. Omit with --all. |

Options:

| Option          | Type    | Required | Default | Description                                                                                                                                      |
| --------------- | ------- | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `--all`         | boolean | no       | False   | Refresh every imported object in the project, across all artifact kinds. Ones that can't be refreshed in place are reported and skipped.         |
| `--git-ref`     | str     | no       |         | Branch, tag, or commit to follow from now on, for a file imported from a Git repo or Calkit project. Recorded, so later refreshes keep using it. |
| `--force`, `-f` | boolean | no       | False   | Overwrite even if the file has been edited since it was imported.                                                                                |
| `--no-commit`   | boolean | no       | False   | Do not commit changes to repo.                                                                                                                   |

<a id="subcommand-sync-overleaf"></a>

#### `calkit sync overleaf`

Sync folders with Overleaf.

Local edits are committed first, and documents changed on either side are rebuilt and saved with the sync.

Usage:

```text
calkit sync overleaf [OPTIONS] [PATHS...]
```

Arguments:

| Argument | Type      | Required | Default | Description                                                                                                      |
| -------- | --------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------- |
| `paths`  | list[str] | no       |         | Paths to sync with Overleaf, e.g., 'paper/paper.pdf'. If not provided, all Overleaf publications will be synced. |

Options:

| Option              | Type    | Required | Default | Description                                                                                                                                                                                                                              |
| ------------------- | ------- | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--no-commit`       | boolean | no       | False   | Do not create a commit in the project repo for this sync. Changes pulled from Overleaf are still applied, but are left staged so you can review or commit them yourself. Changes are always committed and pushed to Overleaf regardless. |
| `--no-push`         | boolean | no       | False   | Do not push the changes to the main project remote. Changes will always be pushed to Overleaf.                                                                                                                                           |
| `--verbose`         | boolean | no       | False   | Enable verbose output.                                                                                                                                                                                                                   |
| `--resolve`, `-r`   | boolean | no       | False   | Mark merge conflicts as resolved before committing.                                                                                                                                                                                      |
| `--push-only`, `-P` | boolean | no       | False   | Only push local files to Overleaf without pulling from Overleaf. Useful when initializing a new Overleaf project from local files.                                                                                                       |
| `--allow-stale`     | boolean | no       | False   | Sync even if the pipeline is out-of-date, which can send stale figures or results to Overleaf.                                                                                                                                           |
| `--any-branch`      | boolean | no       | False   | Sync even if the current branch is missing commits from the default branch.                                                                                                                                                              |
| `--force`, `-f`     | boolean | no       | False   | Overwrite changes made on Overleaf to push-only paths, which the project is meant to be the source of truth for.                                                                                                                         |
| `--no-build`        | boolean | no       | False   | Only sync source files, without rebuilding documents changed on Overleaf.                                                                                                                                                                |
| `--upstream`        | boolean | no       | False   | When rebuilding, also run stages the build depends on.                                                                                                                                                                                   |
| `--no-pull`         | boolean | no       | False   | Don't pull new commits from the project remote first, e.g., from a sync on the hub.                                                                                                                                                      |

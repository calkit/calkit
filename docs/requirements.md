# Project requirements and setup

One major barrier to reproducibility is documenting and repeating
the steps it took to get ready to run a project.
If one relies too much on system-level dependencies,
this can lead to reproducibility issues because a full system is hard to
define with sufficient detail.
Imagine trying to remember every change you've ever made to your computer
and determining which will impact running your project!

Our goal is then to minimize system-level dependencies and configuration
as much as possible,
and what remains should be generally applicable to many projects,
e.g., Docker, uv, and of course Calkit itself.
Conversely, relying on system-wide installations of things like
Python packages is a bad idea.
For software libraries and tools more specific to a project,
use [environments](environments.md).

Requirements can be declared in a project's `calkit.yaml` file
as a list in the `requirements` section,
and these will be checked before running the pipeline when
`calkit run` is called.
This way, when someone else tries to run your project,
they will be notified and can fix the issue before trying again,
which is more convenient than telling them to run through a
list of setup steps in a README.

A requirement can be an app, an environmental variable, a one-time setup
step, or a constraint on the machine itself, like how many CPUs it has.
Environmental variables are useful for configuration of a project that
needs to be unique on each user's machine,
which can also be used to avoid committing secrets to the repo.

<!-- TODO: needs human review -->

Requirements are what has to exist outside a project's environments:
on the machine a stage runs on, e.g., an app installed system-wide or a
number of CPUs, or in the session there, e.g., an env var or a login.
Calkit builds and locks environments,
but only checks requirements, at most offering to install or set them up.
Where a requirement is declared says which stages need it:
the project's apply to every stage,
a machine environment's, i.e., a `system`, `slurm` or `pbs` environment's,
to every stage that runs on that machine,
and a stage's to that stage alone.
A stage's and its machine environment's are checked on the machine where
the stage runs, which is the one running `calkit run` unless the stage
runs in a machine environment with a `host`.
The project's are checked on the machine running `calkit run`.

<!-- prettier-ignore -->
!!! note

    This section used to be called `dependencies`, and that name still
    works, with a deprecation warning. It was renamed because half of
    what belongs here isn't something you can install: a CPU count or an
    amount of memory is required, not depended upon. Set one key or the
    other; setting both is an error, since they'd be two places for the
    same list to drift apart.

The example below, taken from
[this project](https://github.com/petebachant/strava-analysis)
shows both a unique configuration variable (`STRAVA_CLIENT_ID`)
and a secret (`STRAVA_CLIENT_SECRET`)
that allow a different user to use copy and reuse the project without
changing anything.

```yaml
requirements:
  - docker
  - kind: env-var
    name: STRAVA_CLIENT_ID
    notes: >
      The STRAVA_CLIENT_ID and STRAVA_CLIENT_SECRET environmental
      variables can be set in the .env file after creating a Strava
      application at https://www.strava.com/settings/api
  - kind: env-var
    name: STRAVA_CLIENT_SECRET
```

As we can see in the notes for `STRAVA_CLIENT_ID`,
a `.env` file, which is kept out of version control,
can be used to define these variables.
`calkit set-env-var` can be used as a shortcut to set one of these
in lieu of directly editing `.env`.
`calkit check env-vars` can also be run to check for missing variables,
prompting the user for their values and setting them in `.env`.

Additional (non-secret) environmental variables can be set at the project
level in `calkit.yaml` in the `env_vars` map:

```yaml
env_vars:
  MY_ENV_VAR_NAME: the-value-here
  ANOTHER_VAR: another value
```

These will then be set for calls to the `run` and `xenv` commands.

When `calkit run` (or `calkit check reqs`) encounters a missing
`env-var` requirement in an interactive shell, it prompts the user
for a value, writes it to `.env`, and exports it for the rest of the
run.
`calkit status` does the same, except that a variable left unset is
reported rather than treated as fatal, since status reports rather than
enforces.

`calkit check reqs` is also available as `calkit check requirements`,
and, under the key's old name, as `calkit check deps` and
`calkit check dependencies`.
To check some alone, e.g., while debugging them, name them:
`calkit check reqs inkscape docker`.
To look for apps in an environment instead, whether or not anything
requires them, name it too:
`calkit check reqs soffice python --env libreoffice` checks the
environment, then asks for each one's version in it.
A per-variable `default` may be declared so that pressing Enter accepts
the default:

```yaml
requirements:
  - kind: env-var
    name: DB_URL
    default: postgres://localhost:5432/dev
```

In non-interactive contexts (CI), the same missing variable still
raises a clear error so failures aren't silent.

### Env vars that change outputs

<!-- TODO: needs human review -->

An `env-var` requirement is for a value that lets a stage work,
e.g., a token or a client ID, not one that changes what it makes.
Calkit doesn't track its value,
so changing it doesn't put the stage out of date,
and the outputs no longer say how they were made.
Every variable in `.env` reaches every stage,
so it's easy to start reading one, e.g., `MODE=fast`,
and get outputs nobody else can reproduce.

Declare each env var by what it does:

| The env var...                               | Declare it as                     | Changing it                     |
| -------------------------------------------- | --------------------------------- | ------------------------------- |
| changes outputs, e.g., a mode or a threshold | a stage input                     | puts the stage out of date      |
| lets the stage work, e.g., a token           | a requirement                     | doesn't                         |
| shouldn't change outputs, but might          | a requirement with `record: true` | doesn't, but the run records it |
| is a secret, but which one matters           | a requirement with `record: hash` | doesn't, but the run records it |

A stage input makes the stage depend on the env var's value,
so changing it runs the stage again:

```yaml
pipeline:
  stages:
    fit:
      kind: python-script
      script_path: scripts/fit.py
      environment: py
      inputs:
        - kind: env-var
          name: FIT_MODE
```

Better still, if you can,
use a project parameter, a stage argument, or an input file,
which are kept with the project,
so anyone running it gets the same value.

`record` says what a run keeps of a requirement's value,
in `.calkit/stage-runs.json`, as described in
[versions a run had](#versions-a-run-had):

- `false`, the default: only that it was set
- `true`: the value itself, e.g., for `OMP_NUM_THREADS`, which may change
  results slightly, or the path an `env-var-path` points to
- `hash`: its SHA-256, e.g., to tell which account's token fetched some
  data, without keeping the token

```yaml
requirements:
  - kind: env-var
    name: OMP_NUM_THREADS
    record: true
  - kind: env-var
    name: HF_TOKEN
    record: hash
```

A recorded value never puts a stage out of date;
it's there to explain why outputs differ between machines.
Only use `hash` for values that are long and random, e.g., an API token,
since a short or guessable one, e.g., a password,
can be found by hashing guesses.

## Apps collaborators install themselves

<!-- TODO: needs human review -->

Some apps can't be installed for someone,
e.g., because they need a license or a download behind a login,
and each collaborator may put them somewhere different.
An `env-var-path` requirement is an environmental variable holding a path
that must exist,
and its `search_paths` patterns say where that path usually is,
so a project doesn't need its own setup script to find it:

```yaml
requirements:
  - kind: env-var-path
    name: MYAPP_EXE
    description: Path to the MyApp 2.1 executable.
    notes: MyApp needs a license. Download it from https://example.com.
    search_paths:
      - ~/apps/MyApp_2.1.*/MyApp.exe
      - C:/Program Files/MyApp_2.1.*/MyApp.exe
      - /Applications/MyApp.app/Contents/MacOS/MyApp
      - /opt/myapp-2.1.*/bin/myapp
```

List every platform's locations in one requirement,
since patterns that match nothing on a machine are passed over.
They may use `~` and environmental variables, but not `**`,
which keeps the search quick.
Putting the version in a pattern keeps other versions from being
suggested,
e.g., `MyApp_2.1.*` matches 2.1.3 but not 2.10,
and of several matches, the highest version is suggested first.

On a terminal, `calkit check reqs` asks about everything the project
needs at once,
and `calkit run` asks about what the stages it's about to run need:

```text
Missing env var 'MYAPP_EXE', which is a path
  Path to the MyApp 2.1 executable.
  MyApp needs a license. Download it from https://example.com.
Found:
  1. C:\Users\me\apps\MyApp_2.1.3\MyApp.exe
Select a number, enter a path, or enter 'skip' [1]:
```

If nothing is found, a `setup_command` is offered if there is one.
Otherwise, it can be installed while Calkit waits,
and pressing Enter searches again.
The answer is saved in `.env`,
so it's asked once per clone,
and asked again if the path stops existing, e.g., after an upgrade.
If the variable is also set elsewhere, e.g., in the shell,
to a path that doesn't exist,
Calkit uses the one saved in `.env` and says so,
since other programs will still see the old one.
Entering `skip` leaves it unset,
so someone without the app can still run the stages that don't need it,
if it's declared on those stages rather than on the whole project.

Without a terminal, e.g., in CI, a missing path is an error that
gives the `calkit set-env-var` command to fix it,
including what the search found.
On another machine, i.e., for a stage in an environment with a `host`,
the variable is read from that machine's shell and its path is
checked there, without a search.

This only says the path exists.
To check something about what's there, e.g., its version or license,
follow it with a [`setup` requirement](#setup-requirements),
which runs after and can read the variable.

## Machine requirements

It is possible to define requirements of the system on which the
project is being run, e.g., how many CPU cores, how much memory, etc.
For example:

```yaml
requirements:
  - kind: cpu-count
    min: 8
  - kind: memory-gb
    min: 32
  - kind: os
    equals: [Linux, Darwin]
  - kind: calkit-python-version
    version_spec: ">=3.11"
```

<!-- TODO: needs human review -->

`cpu-count` and `memory-gb` take `min` and/or `max`.
Everything else takes `equals`---matched case-insensitively, and a list
means any one of them will do---`matches`, a glob like `*.cluster.edu`
that is matched the same way, or a `version_spec` for properties that
are versions.
The properties available are the machine-describing ones from the table
in [environments](environments.md#system),
plus `gpu-name`, `gpu-vendor` (`amd`, `nvidia` or `apple`) and `gpu-arch`
(e.g., `gfx1201` or `sm_89`), which are met when any of the machine's GPUs
meets them, so an integrated GPU beside a discrete one doesn't get in the
way;
versions of installed tools are reached as an `app` requirement with a
`version_spec` instead, which is one way to say it rather than two.

An entry that constrains nothing is rejected.
If you don't want to constrain a property but do want stages to rerun
when it changes, that's what a `system` environment's
[`lock`](environments.md#system) is for:
requirements gate, locks pin.

Checking these means reading the machine, which is what
`calkit describe system` reports.
A property the machine doesn't report is an error rather than a silent
pass---an unanswerable question isn't a satisfied one.

## MATLAB

<!-- TODO: needs human review -->

Stages that run MATLAB code, i.e., `matlab-script` and `matlab-command`
ones, are best run in a [`matlab` environment](environments.md#matlab),
which locks the release, products, packages, and the project's folders
on the path.
A `matlab` requirement is for stages that run MATLAB themselves,
e.g., with `matlab -batch` in a `shell-command` stage,
which can't use an environment without changing their commands.
It says which release and products, e.g., toolboxes, they need:

```yaml
requirements:
  - kind: matlab
    release: R2024b
    products:
      - Parallel Computing Toolbox
```

The release and products are written as MathWorks writes them,
with spaces or underscores, e.g., `Parallel_Computing_Toolbox`,
and a product the release doesn't have is an error.
Since those stages run `matlab` by name,
it's the MATLAB on the PATH that has to meet the requirement,
and Calkit says where one installed elsewhere is, to add to the PATH.
A missing product can be installed into it with MathWorks'
[`mpm`](https://www.mathworks.com/help/install/ug/mpminstall.html),
which Calkit offers to run.
On GitHub Actions, Calkit's action sets them up.

<!-- TODO: needs human review -->

`release` can allow more than one release,
with comparisons joined by commas, e.g., `">=R2024b,<R2026a"`,
or a list of releases or ranges, any of which will do.
A stage can have its own requirement, which the MATLAB on the PATH
has to meet when it runs.
A `matlab` environment takes the same `release` and `products`,
and finds MATLAB wherever it's installed.

## Stage or environment specific requirements

<!-- TODO: needs human review: the clause on implied apps -->

Requirements in the project's `requirements` section apply to the whole
project, so a machine that doesn't meet them can't run anything.
A requirement that only some stages have can go on those stages, or on
an environment that describes a machine, i.e., a `system`, `slurm` or
`pbs` environment, which applies it to every stage using that
environment.
Other environments, e.g., `conda` or `uv-venv`, describe what's
installed rather than the machine, so they can't declare requirements,
though each [implies](#apps-environments-are-built-with) the app it's
built with;
pair one with a machine instead, as in `cluster:py`:

```yaml
environments:
  ml:
    kind: system
    requirements:
      - matlab
  cluster:
    kind: system
    requirements:
      - kind: hostname
        matches: "*.cluster.edu"
  py:
    kind: uv-venv
    path: requirements.txt
pipeline:
  stages:
    fetch:
      kind: python-script
      script_path: scripts/fetch.py
      environment: cluster:py
      requirements:
        - kind: env-var
          name: DATA_TOKEN
```

On a machine where a stage's requirements, or its environments', aren't
met, `calkit run` skips that stage rather than failing.
The same goes for a stage whose `switch` environment picks nothing
there, or whose `system` environment is locked to another machine.
A `slurm` or `pbs` environment without a `host` requires its
scheduler's `sbatch` or `qsub` on this machine.
Its outputs are kept, so stages that use them still run.
A stage that needs an output a skipped stage hasn't made, e.g., one
made on a cluster and not pulled, is skipped too, as are the stages
after it.
It stays out of date in `calkit status`, which says why it can't run
there, and the run ends by listing the out-of-date stages it skipped.
Requirements of an environment on another machine, e.g., a `system`
environment with a `host`, are checked on that machine by `calkit run`.
`calkit status` and `calkit check reqs` don't connect to other machines,
so they don't check those.

<!-- TODO: needs human review -->

On a terminal, before skipping a stage for requirements this machine
doesn't meet, `calkit run` offers what's missing if the stage would run,
i.e., it's out of date, follows one that is, or is forced,
the same way it does for the project's requirements:
installing an app, running a setup command, or asking for a variable.
A stage that's up to date is never asked about,
and a requirement many stages share is asked about once per run.
This comes after the environments of the other stages are checked,
since checking one can put a stage out of date.
The environments of a stage whose requirements weren't met can't be
checked until they are, so a stage is judged out of date on what they
last recorded, and they're checked once its requirements are met.
If that puts another stage using them out of date, it's offered next.
Declining, or an install that fails, skips the stage as before,
as does running without a terminal, e.g., in CI.

Some skips still fail the run, after the stages that can run have run:

- One of the stages named on the command line, e.g.,
  `calkit run fetch`, is out of date and can't run.
- A stage is out of date and can't run because something is wrong
  rather than because the project says so, e.g., its machine can't be
  reached, one of its environments failed its check, or the app one is
  built with isn't installed.
- Any stage is out of date and can't run, with `calkit run --strict`,
  e.g., in CI for a project whose stages should all run there.
  The `calkit/run` action takes it as `run_args: --strict`.

<!-- TODO: needs human review -->

`calkit check reqs` checks everything a machine needs to run the whole
project: the project's requirements, and those of every stage and
environment, including the app each environment is built with,
except a switch's options it doesn't pick here,
reporting each one that isn't met by where it's declared.
With `--stale`, it only checks what `calkit run` needs now:
the project's requirements, and those of the stages `calkit status`
lists as out of date and of their environments.
Both cover subprojects too.

<!-- TODO: needs human review -->

It lists each requirement it checks under where it's declared,
and how it's met, e.g., where an app was found and its version,
or that a setup step's last pass was reused from the cache,
or what's wrong if it isn't.
An env var is only said to be set, since its value may be a secret.

<!-- TODO: needs human review -->

A stage that [iterates](pipeline/index.md#iteration) can use its values
in its requirements, so each item only needs what it uses,
and an item whose requirements aren't met is skipped on its own.
Quote a value in braces, since YAML reads `{engine}` alone as a mapping:

```yaml
pipeline:
  stages:
    round-trip:
      kind: python-script
      script_path: scripts/round-trip.py
      args:
        - --engine={engine}
      iterate_over:
        - arg_name: engine
          values: [word, libreoffice]
      requirements:
        - "{engine}"
```

Calkit finds Microsoft Word and LibreOffice where they install,
even off the PATH,
so `word` and `libreoffice` work as app requirements.
`matlab` works as one too, for the MATLAB on the PATH.

<!-- TODO: needs human review -->

### Apps environments are built with

A stage needs the app its environments are built with on the machine
where it runs, so that app is a requirement without being declared:

| Environment kind                                                 | App       |
| ---------------------------------------------------------------- | --------- |
| `conda`                                                          | `conda`   |
| `uv`, `uv-venv`                                                  | `uv`      |
| [A script's own](environments.md#scripts-that-declare-their-own) | `uv`      |
| `pixi`                                                           | `pixi`    |
| `julia`                                                          | `julia`   |
| `renv`                                                           | `Rscript` |
| `nix`                                                            | `nix`     |
| `docker`, `matlab-docker`                                        | `docker`  |

<!-- TODO: needs human review -->

Stages of a kind that runs an app installed on the machine
need that app too, whatever environment they're in:

| Stage kind        | App        |
| ----------------- | ---------- |
| `word-to-pdf`     | `word`     |
| `inkscape-export` | `inkscape` |
| `gimp-export`     | `gimp`     |

An `inkscape-export` or `gimp-export` stage in an environment,
e.g., a Docker one, runs its app there instead,
so it needs what the environment is built with rather than the app,
unless the environment only names a machine.
`calkit check reqs` checks that environment, then asks for the app's
version in it,
e.g., `inkscape: 1.4.2 in environment 'inkscape'`.

If one of these is declared where the stage runs, i.e., in the
project's requirements, or, unless the stage runs on another machine,
in its own or those of its environments,
e.g., with a `version_spec` or `setup_command`,
that's what's checked instead.
Declaring `R` covers `Rscript` too, since R ships it,
and declaring `juliaup` covers `julia`.
`mamba` doesn't count for `conda`, since Calkit runs `conda` itself to
check and build a Conda environment.
`calkit run` and `calkit check reqs` count declarations the same way,
so one on another stage doesn't count.
Lacking one of these isn't the project saying a stage can't run here, so
on a terminal `calkit run` offers to
[install](#auto-installing-apps) it.
Otherwise, it prints the install command and skips the stage,
and if the stage is out of date, the run fails.
`calkit check reqs` checks them too, except for an environment only
used on another machine.

Without a terminal, where an app is declared changes what a run on a
machine without it does, e.g., for Conda:
declared in the project's requirements, it stops the run before any
stage runs;
declared in a stage's, that stage is skipped as one that can't run here;
and not declared, the stage is skipped too, but the run fails if the
stage is out of date.

## Versions a run had

<!-- TODO: needs human review -->

When a stage runs, Calkit records what it found for each of the stage's
requirements and its environments', in `.calkit/stage-runs.json`,
which is committed with its outputs.
They're grouped by kind, so an app and an env var with the same name
don't collide:

```json
"requirements": {
  "apps": {"pandoc": "3.8.2", "inkscape": "1.4"},
  "env_vars": {
    "ZENODO_TOKEN": null,
    "OMP_NUM_THREADS": "8",
    "HF_TOKEN": {"sha256": "9f86d081884c7d65..."}
  },
  "setup": ["logged in to the cluster"],
  "matlab": {"release": "R2024b", "products": ["Parallel_Computing_Toolbox"]}
}
```

`apps` has the version of each app,
including one the stage runs without declaring it,
e.g., Inkscape for an `inkscape-export` stage.
`env_vars` has each env var that was set,
with what its requirement's `record` says to keep of its value:
`null` for nothing, the default, since it may be a secret,
the value, or its hash.
`setup` lists the setup steps that passed.
`matlab` has the MATLAB release found and the products required.
Calkit's own version and the machine's, e.g., its memory,
are recorded with every run, as `calkit_version` and `system`.
These say why outputs differ between machines, or why a stage failed on
one.

An app's version is also checked against its `version_spec` later,
e.g., in CI, from the committed record alone.
If the version the stage last ran with is outside the spec,
e.g., `pandoc>=3.8` was declared after a run with Pandoc 3.1,
`calkit status` lists the stage as out of date, with
`unmet requirements: pandoc 3.1 (needs >=3.8)`,
and `calkit run` runs it again.
A MATLAB release the requirement no longer allows does the same.
Any version inside the spec will do, so outputs made on one machine
count on another with a different version in the range.
If results depend on a tool's exact version instead,
lock it in a `system` environment's [`lock`](environments.md#system),
e.g., `gcc-version`,
so any change to it puts the stages using it out of date:
requirements gate, locks pin.

An env var requirement is meant to let a stage work, e.g., a token,
not to change what it makes,
so its recorded value is never judged;
see [env vars that change outputs](#env-vars-that-change-outputs).

## Pinning the Calkit CLI version

A project can declare which version of the Calkit CLI it needs by
listing `calkit` itself as a requirement with a
[PEP 440](https://peps.python.org/pep-0440/) version specifier:

```yaml
requirements:
  - calkit>=0.38
```

Equivalent flat-dict form, useful when you want to add a `notes` field:

```yaml
requirements:
  - name: calkit
    kind: app
    version_spec: ">=0.38"
```

If the running CLI doesn't satisfy the spec, `calkit run` aborts with
a fix-it message pointing at two options: re-run against a pinned
version using `--use-version` (see below), or upgrade in place with
`calkit upgrade`.

### Running against a specific Calkit version

Use the top-level `--use-version` flag to re-invoke the CLI under a
specific `calkit-python` release without changing your installation.
This is the easiest way to bring a clone up to a working baseline:

```sh
calkit --use-version 0.38 run
```

Under the hood this re-execs as:

```sh
uvx --from calkit-python@0.38 calkit run
```

so it requires [uv](https://docs.astral.sh/uv/) (specifically `uvx`)
on `PATH`.
You can pass a bare version (`0.38`, treated as an exact pin) or a
PEP 440 specifier (`>=0.38`, `==0.38.1`, etc.).
Arguments after `--use-version <ver>` are forwarded to the child
process verbatim;
use `--` if you need to pass through a flag that would otherwise be
parsed by the parent (e.g. `calkit --use-version 0.3 -- --version`).

## Auto-installing apps

For a set of well-known apps, Calkit ships with a registry of
upstream installers and can offer to run them when the app is missing.
On an interactive terminal `calkit run` (and `calkit check reqs`)
will prompt before installing;
in CI the same path prints the install command as a fix-it and exits
non-zero.
Installing is always opt-in: nothing runs without a yes at the prompt
or `--yes` on the command line.

<!-- TODO: needs human review: gh, make, Office, rig, typst, bun,
LibreOffice, and Pandoc rows -->

Apps currently in the registry:

| Name                          | Installer                                                                                                                           |
| ----------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `pixi`                        | `curl -fsSL https://pixi.sh/install.sh \| sh` on Unix, `winget` on Windows                                                          |
| `uv`                          | `curl -LsSf https://astral.sh/uv/install.sh \| sh` on Unix, upstream PowerShell script on Windows                                   |
| `rig`                         | upstream script on Unix, upstream PowerShell script on Windows                                                                      |
| `rustup`, `cargo`             | upstream `rustup` script on Unix, `winget` on Windows                                                                               |
| `juliaup`, `julia`            | upstream `juliaup` script on Unix, `winget` on Windows                                                                              |
| `nix`                         | [Determinate Systems installer](https://install.determinate.systems) on Unix; WSL2-only on Windows                                  |
| `conda`, `mamba`              | [Miniforge](https://conda-forge.org/miniforge/) in batch mode, into `~/miniforge3`                                                  |
| `git`                         | `xcode-select --install` on macOS, `winget` on Windows                                                                              |
| `gh`                          | Homebrew on macOS, `pixi global install gh` on Linux, `winget` on Windows                                                           |
| `typst`                       | Homebrew on macOS, `pixi global install typst` on Linux, `winget` on Windows                                                        |
| `bk`                          | Buildkite's tap on macOS, the release binary into `~/.local/bin` on Linux, `winget` on Windows; also `calkit install buildkite-cli` |
| `make`                        | `winget` on Windows; comes with the developer tools elsewhere                                                                       |
| `docker`                      | Homebrew cask on macOS, `get.docker.com` on Linux, `winget` on Windows, enabling Virtual Machine Platform first if needed           |
| `colima`                      | Homebrew on macOS, with the Docker CLI unless one is already installed                                                              |
| `code`                        | VS Code's own download on macOS, `winget` on Windows; also `calkit install vscode`                                                  |
| `R`, `Rscript`                | Homebrew cask on macOS, `winget` on Windows                                                                                         |
| `word`, `excel`, `powerpoint` | Homebrew cask on macOS; Microsoft 365 Apps, with all three, from `winget` on Windows                                                |
| `pandoc`                      | Homebrew on macOS, `winget` on Windows                                                                                              |
| `node`, `npm`, `npx`          | Homebrew on macOS, [nvm](https://github.com/nvm-sh/nvm) on Linux, `winget` on Windows; also `calkit install nodejs`                 |
| `bun`                         | upstream script on Unix, upstream PowerShell script on Windows                                                                      |
| `libreoffice`, `soffice`      | Homebrew cask on macOS, Writer and Math from `apt-get` or `dnf` on Linux, `winget` on Windows                                       |
| `claude`                      | upstream script; then adds Calkit's plugin                                                                                          |
| `codex`                       | upstream script; then adds Calkit's plugin                                                                                          |
| `opencode`                    | upstream script on Unix; then adds Calkit's plugin                                                                                  |
| `brew`                        | the upstream Homebrew script, macOS only                                                                                            |
| `choco`                       | the upstream Chocolatey script in an elevated shell, Windows only                                                                   |

Run `calkit list installers` for the live list.
On Linux, Git, VS Code, R, and Pandoc come from the system package manager,
so those entries print what to run rather than guessing which one.

<!-- TODO: needs human review -->

Colima isn't needed on Linux, where Docker runs natively,
so there it points to Docker Engine instead,
and it doesn't run on Windows, so there it points to Docker Desktop.
After installing it, `colima start` starts its VM.

<!-- TODO: needs human review -->

On Windows, Docker Desktop needs Windows 10 22H2 or Windows 11 23H2 or
later, and WSL 2.1.5 or later.
Before installing it, Calkit says what to run for either if this machine
doesn't have it.
The install enables Virtual Machine Platform if it isn't already,
from an elevated shell, after which Windows needs a restart.

Some entries depend on another, e.g., R on macOS is installed with
Homebrew.
Those prerequisites are prompted for first, one at a time,
so saying yes to one thing never silently installs another.

You can also trigger an install directly:

```sh
calkit install pixi          # prompts before running
calkit install pixi --yes    # non-interactive (scripts, CI provisioning)
```

After a successful install, Calkit prepends the installer's known
output directory (e.g. `~/.pixi/bin`) to `PATH` for the current
process, so the very next requirement check sees the new binary
without requiring a shell restart.

Every app Calkit installs is recorded in `~/.calkit/installed.json`,
with the date and the command that was run,
and `calkit list installers` marks those entries.
That way there's always a record of what Calkit changed on the machine.

<!-- TODO: needs human review -->

`calkit list installers` says what Calkit can install;
`calkit list installed` says what this machine has.
It reports each app's resolved path, rather than a yes,
since which copy is found is usually what's worth seeing,
and it marks the ones Calkit installed.
Pass `--all` to include the ones that aren't installed.
An app installed some other way still counts,
because it satisfies a requirement just the same.

<!-- TODO: needs human review -->

A project can say how to install an app itself with a `setup_command`,
which is offered the same way,
in place of any installer in the registry,
e.g., for an app the registry doesn't have:

```yaml
requirements:
  - kind: app
    name: gh
    setup_command: brew install gh
    description: Downloads the raw data from the lab's GitHub releases.
```

A missing app's `description`, if it has one,
is shown when Calkit asks to install it and in the error if it's still
missing.

## Setup requirements

Some preconditions aren't files or environment variables---they're
one-time per-machine actions like `gh auth login` or
`huggingface-cli login`.
The `setup` requirement kind captures these declaratively:

```yaml
requirements:
  - pixi
  - kind: setup
    name: Authenticate GitHub CLI
    check_command: calkit xenv -n analysis -- gh auth status
    setup_command: calkit xenv -n analysis -- gh auth login
    description: >
      Authenticate the GitHub CLI, which is used by the data-fetching
      stage of the pipeline. Run this once per clone; the pipeline can
      then pull data from GitHub without further prompts.
```

Each `setup` requirement declares:

- `check_command`: a shell command whose exit code determines whether
  the requirement is satisfied (exit `0` = satisfied). Required.
- `setup_command`: optional. On an interactive terminal Calkit asks
  before running it; in CI Calkit prints it as a fix-it and aborts.
- `description`: optional human-readable explanation; used in error
  messages and `calkit list`.
- `name`: optional. If omitted, Calkit synthesizes a stable name from
  a hash of `check_command`, so anonymous setup steps still get a
  predictable identifier in error messages.
- `cache_ttl`: optional. See below.

To run a `check_command` or `setup_command` inside one of the project's
environments, prefix it with `calkit xenv -n <env> --` explicitly --
there is no implicit wrap, because explicit is easier to debug when a
command fails.

### Caching setup checks

Probing a network-bound check (like `gh auth status`) on every
`calkit run` is wasteful and slow.
Calkit caches successful setup checks under
`.calkit/local/dep-checks.sqlite` (which is `.gitignore`d) for one day
by default.

The cache invalidates automatically whenever the `check_command` itself
changes, so editing `calkit.yaml` never silently relies on a stale
"passed" result.

To override the TTL for a single requirement, set `cache_ttl` to a duration
string (`30s`, `5m`, `2h`, `7d`, `1w`) or a bare integer number of
seconds.
`cache_ttl: 0` disables caching for that requirement:

```yaml
requirements:
  - kind: setup
    name: AWS credentials are valid
    check_command: aws sts get-caller-identity
    cache_ttl: 1h # re-check at most hourly
  - kind: setup
    name: Daily license check
    check_command: ./scripts/check-license.sh
    cache_ttl: 0 # always re-probe
```

To force a re-probe of every cached setup requirement on a single
invocation, pass `--no-cache`:

```sh
calkit check reqs --no-cache
```

## Fonts

<!-- TODO: needs human review -->

A `font` requirement says font files a project needs installed,
e.g., so figures made by MATLAB or Mermaid match a paper's font:

```yaml
requirements:
  - kind: font
    name: Charis SIL
    path: fonts/CharisSIL-*.ttf
```

`path` is where the files are in the project:
a file, a folder, a glob pattern, or a list of them.
The files may be stored with DVC;
if they haven't been pulled, Calkit says so.
`name` is optional when there's a `path`, and defaults to it.

<!-- TODO: needs human review -->

Without a `path`, a `font` requirement is a font's family name,
e.g., `name: Charis SIL`,
which is met if a font of that family is installed,
but can't be installed by Calkit.
A [`mermaid-export` stage](pipeline/index.md#mermaid-export) requires the
font its diagram names this way,
unless the project declares one by that name.

A font is installed if a file of the same name is in one of the machine's
font folders.
What's missing is offered to be installed for the user,
which needs no admin rights,
in the folder that platform's apps read fonts from:

| Platform | Folder                                   |
| -------- | ---------------------------------------- |
| macOS    | `~/Library/Fonts`                        |
| Linux    | `~/.local/share/fonts`                   |
| Windows  | `%LOCALAPPDATA%\Microsoft\Windows\Fonts` |

On Linux, the fontconfig cache is refreshed after,
and on Windows, the font is registered for the user.
This is the user's own home folder even when the project's `env_vars` set
`HOME` elsewhere.

Fonts installed on the machine aren't seen inside a Docker environment's
container, so copy them into its image instead.

## Installing what's missing without asking

<!-- TODO: needs human review -->

`calkit check reqs --install` installs or sets up what's missing without
asking:
apps Calkit has an installer for,
fonts,
and the `setup_command` of a `setup` requirement.
It's meant for CI, where there's no one to ask.
`calkit run` does the same for the project and the stages it runs when
the `CALKIT_INSTALL_REQS` env var is `1`,
which the Calkit GitHub Action sets with `install_requirements: true`.
An env var still needs a value from somewhere,
e.g., a secret in the CI service,
and is only asked for on a terminal.

## Ordering and the requirement flow

Within a single `calkit run` or `calkit check reqs`, Calkit processes
requirements in this order regardless of the order they appear in
`calkit.yaml`:

<!-- TODO: needs human review: matlab and aws-credentials items -->

1. **machine properties**: First, because a machine too small to run
   the project at all should say so before anything is installed on it.
2. **`env-var` and `env-var-path`**: Prompted next so installers and
   setup steps can read newly-set variables.
3. **`app`**: Environment managers like `pixi` and `uv` must exist before
   any setup step that runs inside one of those environments. Missing
   apps with a `setup_command` or a registered installer trigger the
   auto-install prompt here.
4. **`matlab`**: The MATLAB on `PATH`, with the release and products
   the requirement names.
5. **`font`**: Installed for the user from the project's files.
6. **`setup`**: After those, since `check_command` typically wraps
   `calkit xenv` and depends on both apps and env vars.
7. **`aws-credentials`**: Last, since they need the AWS CLI and may be
   set up by a `setup` step.

This ordering means a single fresh-clone `calkit run` can prompt for
secrets, install `pixi`, build the environment, and authenticate the
GitHub CLI without any manual setup steps in between.

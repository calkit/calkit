# Environments

A computational environment describes the
necessary conditions for code to run properly.
Ensuring that every stage in your pipeline is run within a
defined environment is a great way to improve reproducibility.
Typically these will be created inside the global system environment,
where the system environment has an environment manager installed.
Because the system environment itself is somewhat of a "primary artifact"
(cf. [reproducibility](./reproducibility.md)), i.e.,
it is manually manipulated by the user,
we want to minimize its uniqueness or changes to it,
since there's a risk we may not properly document its state.
This means we want to limit foundational dependencies to very common tools
like Git, common shells like Bash, and environment managers.

There are many different environment management tools out there to choose
from, and Calkit attempts to provide a similar interface for all of them.
Calkit also attempts to enforce
their usage in such a way that all important information about the environment
is captured locally in the project in so-called "lock files."
This way, the project can be moved to other machines
without needing to worry about manually installing packages.

Calkit provides a means for defining or declaring environments
inside a project's `calkit.yaml` file.
There is also a command line utility `calkit xenv`
for executing a command in one
of these, which ensures that the environment
matches its specification before execution.

## Environment types and definitions

Calkit supports the following environment types:

- [Docker](https://docker.com)
- [Apptainer](https://apptainer.org)
- [Conda](https://docs.conda.io/projects/conda/en/stable/)
- [`venv`](https://docs.python.org/3/library/venv.html)
  (included in the Python standard library)
- [`uv`](https://docs.astral.sh/uv/) (both `venv` and project-based)
- [Pixi](https://github.com/prefix-dev/pixi)
- [`renv`](https://rstudio.github.io/renv/index.html)
- [Julia](https://julialang.org/)
- [MATLAB](https://www.mathworks.com/products/matlab.html)
- [Nix](https://nixos.org/) (flake-based)
- [npm](https://docs.npmjs.com/) and [Bun](https://bun.com/),
  for JavaScript packages
- [SLURM](https://slurm.schedmd.com/documentation.html), PBS, and
  [HTCondor](https://htcondor.org) job schedulers
- `system` (the machine itself, local or reached over SSH)

Environment definitions live in the project's `calkit.yaml` file
in the `environments` section.
Most environments will have a `path` property pointing to a file
that lists the necessary dependencies--the "spec."
For example, a Python virtual environment or "venv" can be defined as
a simple list of dependencies in a `requirements.txt` file,
which might look like:

```
pandas>=2
polars==0.17.1
matplotlib
```

## Automatic detection

For common environment types,
Calkit will register a new environment upon its first use with `calkit xenv`.
For example, if you run:

```sh
calkit xenv python scripts/run.py
```

Calkit will attempt to find an environment spec, create the environment,
save it in `calkit.yaml`, export a lock file,
and run the command in that environment.
If there are multiple env specs, e.g., `requirements.txt` and `environment.yml`,
you can provide the path, e.g.,

```sh
calkit xenv -p environment.yml python scripts/run.py
```

and Calkit will use that one to create the environment and save the path in
`calkit.yaml`.

## Checking, syncing, and executing

An environment can be checked that it matches its specification with:

```sh
calkit check env --name {env-name}
```

This will produce a "lock file"
(inside the project's `.calkit/env-locks`
directory if the environment manager doesn't export lock files by default),
which uniquely identifies the actual environment that was
created to help diagnose reproducibility issues down the road.

A command can be executed in an environment with:

```sh
calkit xenv --name {env-name} -- {command}
```

Before the command is executed,
Calkit will check that the environment matches its specification,
and if it needs to be updated,
that will be done before execution.

<!-- TODO: needs human review -->

To work in an environment interactively,
e.g., to try things out in Python or run a few commands in a row,
open a shell with it activated:

```sh
calkit shell -e {env-name}
```

This checks the environment, creating it if it doesn't exist yet,
and then opens your shell with the environment's programs first on `PATH`,
the variables its kind sets, e.g., `VIRTUAL_ENV` or `CONDA_PREFIX`,
and its name at the start of the prompt.
Your shell's startup files are read as usual,
and the environment is activated after them,
so it comes first even if they activate another, e.g., Conda's `base`.
Run `exit` to leave.
It works with Conda, uv, venv, Pixi, npm, and Bun environments,
and opens a Docker environment's shell in its container.
For other kinds, run programs in them with `calkit xenv`.

On macOS and Linux, the shell is the one in `SHELL`,
and on Windows, it's PowerShell.
Pick another with `--shell`, e.g., `calkit shell -e main --shell bash`.

All project environments can be checked at once with:

```sh
calkit check envs
```

## Specs, locks, and when environments change

Each environment has two descriptors in the project:

- The **spec** is where the dependencies are declared:
  a `requirements.txt`, `environment.yml`,
  `pyproject.toml`, Dockerfile, or the name of a Docker image.
  It says what you asked for, sometimes loosely, e.g., `pandas>=2` or
  `texlive/texlive:latest`.
- The **lock** is what Calkit or the environment manager writes after
  building the environment: the exact package versions, or for Docker, the
  image's digest and layers.
  It describes the environment precisely,
  and it's committed with the project,
  so it can be reproduced elsewhere.

Stages depend on the lock, not the spec.
A stage reruns when its environment's lock changes,
and doesn't when nothing in the lock changed.

An environment is checked before anything runs in it,
i.e., by `calkit run`, `calkit status`, `calkit xenv`, and
`calkit check env(s)`.
A check does one of four things:

1. **Nothing**, if the environment on this machine matches its lock.
2. **Recreate it from the lock**, if the spec hasn't changed but the
   environment is missing here or doesn't match, e.g., on a fresh clone, or
   after a `docker system prune`.
   Calkit installs the locked versions, or fetches the locked image
   (see [How images are fetched](#how-images-are-fetched)),
   which can mean downloading.
   The result is identical to what the lock describes,
   so the lock doesn't change and no stage reruns.
3. **Build it from the spec and write a new lock**, if the spec changed or
   there's no lock yet.
   Stages using the environment rerun.
4. **Fail**, if the lock still matches the spec but it's not possible
   to create, e.g., a package version deleted from its index,
   or a Docker image that was never pushed or is private.
   The environment and its lock are left alone,
   since building from the spec would give a different environment,
   and rerunning stages in it isn't something to do without being asked.

A newer release of something the spec allows,
e.g., a new `latest` image or a newer `pandas`,
doesn't get applied to a locked environment without explicit instruction.
To update, or to get past a failed check,
relock the environment, which resolves and rebuilds it from the spec:

```sh
calkit update env --name {env-name} --lock
```

<!-- TODO: needs human review -->

## Renaming an environment

To rename an environment, use `calkit rename environment`,
or `calkit mv env` for short, e.g.:

```sh
calkit rename env py analysis
```

This updates what refers to it in `calkit.yaml`,
i.e., the stages using it, including as part of another,
e.g., `cluster:py`, other environments, and notebooks.
Its lock is moved, and the runs of the stages using it are updated in
`dvc.lock` and `.calkit/stage-runs.json`,
so they don't run again, unless they use a switch with the environment
as an option, or use its name for something else,
e.g., in an output's path.
If the pipeline wouldn't work afterward,
e.g., since the environment is named in `parameters` or in a Markdown
file's code blocks, nothing is changed.
A Docker image named after the environment keeps its name,
by setting `image` to it, so it isn't built again.
The changes are committed, unless `--no-commit` is passed,
and `--dry-run` shows what would change without changing anything.

## Inspecting environment paths

To see where an environment's specification and lock file live, use:

```sh
calkit describe env --name {env-name}
```

Adding `--json` prints the same information as machine-readable JSON,
which is handy for other tools that need to locate these files:

```sh
calkit describe env --name {env-name} --json
```

The output is a single line, shown formatted here for readability
(pipe it through something like `jq` to format it yourself):

```json
{
  "kind": "uv-venv",
  "spec_path": "requirements.txt",
  "lock_path": ".calkit/env-locks/my-env/linux-64.txt",
  "prefix": null,
  "python": "3.13"
}
```

All keys are always present, so a null value means the field doesn't apply
to that kind of environment.
To describe every environment at once, keyed by name, use
`calkit describe envs [--json]`.

## Choosing an environment type

So which type of environment should you use?
The short answer is: any.
Any environment is better than none,
where none means installing dependencies in the global host machine
environment.
If you want the long answer, keep reading.

Docker is probably the most reproducible out of any environment type,
since a Docker image includes information about the operating system.
If it's convenient, e.g., if an image already contains all the necessary
dependencies, go with a Docker environment.
However, in some cases Docker may be a bit heavier than necessary.

If you're running Python code,
a `uv` project environment is a good default choice.
It's defined by a `pyproject.toml` and locked by a `uv.lock`,
the standard files for a Python project,
and `uv` is very easy to install and very fast.
If your project already has a `requirements.txt` you'd like to keep,
a `uv-venv` environment can use it as is.

If you have non-Python dependencies that depend on complex compiled binaries
(as scientific and engineering oriented tooling often does)
and a `uv` environment can't be built on your machine,
a Conda environment is a good choice.
However, Pixi has access to the same packages and is a bit faster.
It's sort of like `uv` for Conda packages,
and is similarly very easy to install.

If you're working on a machine for which you don't have control to install
dependencies,
or working as part of a team,
a plain old Python `venv` could be the best option.

Again,
try not to get too hung up on the decision of which environment type to use.
Try one and see how it goes.
Calkit should make the experience similar for all types.

## Examples

Creating any type of environment from the Calkit CLI
follows a similar pattern starting with `calkit new`.
You can view the help output with `calkit new --help` and filter it down to
environment-related commands with `calkit new --help | grep env`.

### Docker

A new Docker environment can be added to the project with
`calkit new docker-env`.
A Docker environment can use an existing image,
e.g., from Docker Hub, or it can create a new image, e.g.,
from a `Dockerfile` stored in the project repo.

Let's say you want to add an OpenFOAM environment to your project.
This can be achieved with something like:

```sh
calkit new docker-env --image microfluidica/openfoam:2412 --name foam
```

Then you can run a command in that environment with:

```sh
calkit xenv -n foam -- icoFoam -help
```

You can similarly jump into an interactive `bash` terminal with:

```sh
calkit xenv -n foam bash
```

Some Docker images are CLI tools with an image entrypoint already defined
(for example `minlag/mermaid-cli`).
In that case, use `command_mode: entrypoint` so Calkit passes your command
arguments directly to the container entrypoint instead of running
`shell -c ...`.

```yaml
# In calkit.yaml
environments:
  mermaid:
    kind: docker
    image: minlag/mermaid-cli
    wdir: /data
    command_mode: entrypoint
```

Then execute with:

```sh
calkit xenv -n mermaid -- \
  -i figures/my-mermaid-diagram.mmd \
  -o figures/my-mermaid-diagram.pdf
```

But what if there isn't an image out there that has everything you need
already installed into it?
In this case, you can define and build a new derived image in the project
by using the `--from` parameter,
optionally adding predefined "layers" to the image with `--add-layer`.
This will produce a Dockerfile defining the image,
and when that environment is run with `calkit xenv`,
that image will be built and a lock file produced.

For example, running:

```sh
calkit new docker-env \
    --from microfluidica/openfoam:2412 \
    --name foam2 \
    --add-layer miniforge
```

will create a Dockerfile in the project and add the environment
named `foam2` to the `calkit.yaml` file.
Calling `calkit xenv -n foam2 bash` will cause the image to be built
and a lock file `Dockerfile-lock.json` to be created.
Note that the Dockerfile path can be controlled with the `--path` option.

You can go in and modify the Dockerfile, e.g.,
to add more installation commands,
and another call to `calkit xenv -n foam2` will kick off a rebuild
automatically,
since the lock file will no longer match the Dockerfile.

If you're copying local files into the Docker image,
you can declare these
dependencies in the environment definition so the content of those will be
tracked as well:

```yaml
# In calkit.yaml
environments:
  foam2:
    kind: docker
    image: foam2
    inputs:
      - src/mySolver.C
```

<!-- prettier-ignore -->
!!! note

    This key used to be called `deps`, and is still read under that name so
    projects that predate the rename keep working, though Calkit will ask
    you to rename it and support will be dropped in a future release.
    `inputs` is the documented spelling, and is what `system`, `slurm`, and
    `pbs` environments use for the files their setup commands read.

This highlights Calkit's declarative design philosophy.
Simply declare the environment and use it in a pipeline stage
and Calkit will ensure it is built and up to date.
There is no need to think about building images as a separate step.

#### Caching images in a registry

An image built from a Dockerfile can take a long time to build,
and once it's gone from the local Docker image store,
rebuilding it is the only way to get it back.
Worse, a rebuild isn't guaranteed to produce the same image,
since the packages the Dockerfile installs move on over time.

Setting `registry` on the environment lets `calkit push` publish the
image, so that Calkit can pull it back by digest whenever it's missing
rather than rebuilding it:

```yaml
# In calkit.yaml
environments:
  foam2:
    kind: docker
    path: Dockerfile
    image: foam2
    registry: ghcr.io
```

`image` can be left out when there's a `path` to build from,
in which case the image is named after the project and the environment,
e.g., `someone/some-project.foam2`,
matching how the environment's Jupyter kernel is named.
An environment defined purely by someone else's image has to name it.

That name comes from `owner` and `name` in `calkit.yaml`,
or from the Git remote if they're not set.
A project with neither says nothing about what it's called,
and Calkit asks for `image`, or for `owner` and `name`, rather than
naming the image after the directory the project happens to sit in,
which would rename the image whenever the directory moved.

`ghcr.io` on its own resolves to the project's namespace in the GitHub
Container Registry, e.g., `ghcr.io/someone/some-project`,
naming the registry rather than leaving it to be worked out,
but any registry prefix works,
and leaving `registry` unset or null keeps images local.
The lock file records the image's digest,
so what gets pulled back is exactly what was built,
and Calkit checks the image's layers against the lock after pulling.

<!-- prettier-ignore -->
!!! note

    Pushing to a registry requires being logged into it. When the GitHub
    Container Registry refuses a push, Calkit logs in with the token it
    already holds for the GitHub API and tries again, which is usually
    enough: Calkit's GitHub App is granted permission to write packages.
    Only if that push is refused too does it open GitHub to create a token
    with the `write:packages` scope, saving that token once a push has
    actually succeeded with it, so it only has to be done once. In GitHub
    Actions, the `calkit/calkit/actions/run` action logs in automatically,
    so long as the workflow grants the `packages: write` permission.

<!-- prettier-ignore -->
!!! note

    The token is kept in the system keyring as
    `github_packages_token`, not in `~/.calkit/config.yaml`. Read or replace
    it with `calkit config get`/`set github_packages_token`. Logging in also
    leaves a copy in Docker's own credential store, which
    `docker logout ghcr.io` clears.

`calkit push` sends the images of every environment with a `registry` set,
alongside Git and DVC, skipping any the registry already has.
An environment built before its registry was configured is pushed as-is,
without being rebuilt first.
A project with no image to send never reaches a registry at all:
an environment with no `registry`, or one whose image was never built on
this machine, is settled locally rather than with a round-trip and a
request for credentials.
Writing digests into lock files is a check's job, not a push's,
so a push leaves the lock files alone.
Pass `--no-docker` to skip images, or name what to send:
`calkit push docker` publishes the images and nothing else, which is
handy mid-work when the code isn't ready to go out with them.
Checking an environment builds or pulls whatever the project needs to
run, and leaves publishing to `calkit push`.
The digest goes into the lock file as soon as the image is built, since a
manifest is content-addressed: the digest an image is built with is the
one it has once it's pushed, so pushing it leaves the lock alone.

<!-- prettier-ignore -->
!!! note

    That holds where the Docker daemon uses the containerd image store,
    which writes a manifest for an image as it builds it. The older image
    store writes none until the image is pushed, so there's no digest to
    record before then, and checking, which doesn't push, records none and
    warns.
    With no registry set there's nowhere to push and nothing to record:
    the lock file names no image to pull, so everyone else rebuilds it,
    which Calkit warns about after building. `docker info` reports which
    store is in use, the containerd one as a driver type of
    `io.containerd.snapshotter.v1`.

    In GitHub Actions, the `calkit/calkit/actions/run` action switches
    Linux runners to the containerd image store when the project has Docker
    environments.

To rebuild or repull an image and write fresh lock files, e.g., after an
image's tag has been moved out from under the digest in the lock, run:

```sh
calkit update docker-env --name foam2 --lock
```

#### Locking multiple platforms

A Docker environment is locked per architecture, in
`.calkit/env-locks/{name}`.
Calkit reads the image's manifest from the registry and writes a lock file
for each platform it provides, not just the one it's running on,
so moving a project between an `arm64` laptop and an `amd64` server doesn't
invalidate every stage in the environment.

Images from a registry are multi-platform already.
An image built from a Dockerfile is built for one platform by default;
to build and lock more than one, declare them:

```yaml
# In calkit.yaml
environments:
  foam2:
    kind: docker
    path: Dockerfile
    image: foam2
    registry: ghcr.io
    build_platforms:
      - linux/amd64
      - linux/arm64
```

Building for multiple platforms requires a registry,
since a multi-platform image can only be kept in one.

<!-- TODO: needs human review -->

An environment that sets `platform`, e.g., `linux/amd64`,
runs that platform's image on every machine, emulating it where it must,
so it has one lock file, for that platform's architecture,
whichever machine checks it.
Checking it removes lock files left in its folder for other architectures,
since they'd describe images it never runs.

#### How images are fetched

The lock file for a Docker environment records the exact image its stages
ran in: its layers, and the digests it can be pulled back by.
Whenever an environment is checked, e.g., as part of `calkit run`,
Calkit works from that record rather than assuming a rebuild will do,
since building the same Dockerfile again produces a different image once
the packages it installs have moved on.

If the image named in `calkit.yaml` is already in the local Docker image
store and its layers match the lock, there's nothing to do.
Otherwise Calkit tries, in order:

1. **Pull the digest in the lock**, from the environment's registry if it
   has one, or from wherever the image came from originally. This is the
   usual case for an image deleted by a `docker system prune`, or for a
   collaborator who's never built it. The layers of whatever comes back are
   checked against the lock, so a tag that's been moved out from under the
   digest can't quietly substitute a different image.
2. **Fetch it from a project release.** Releases record the images they
   archived (see
   [Archiving Docker images](releases.md#archiving-docker-images)), so if
   no registry can serve the image, Calkit looks through the project's
   releases for one whose layers match the lock, downloads it from Zenodo,
   loads it into Docker, and checks its layers again. This is what keeps an
   old version of a project reproducible after a registry has dropped the
   image, or after the account that published it is gone.
3. **Fail**, if the lock names a digest and neither of those worked.
   Building again or pulling the tag would give an image that isn't the one
   the lock describes, so the check stops and leaves the lock alone.
   The error says what to do: log in or make the image public, push it
   from the machine that built it, or relock with
   `calkit update env --name {env-name} --lock`.
   Only a lock that names no digest, i.e., for an environment with no
   `registry`, or an image store that records no digest, is rebuilt here,
   and rewritten to record what was built.

The effect is that deleting an image locally costs a download rather than a
rebuild, and doesn't invalidate any stage that used it, since the lock file
doesn't change.

A downloaded release image is cached under `.calkit/local/container-images`
so it isn't fetched twice.
Fetching from a release needs the release to have been published, since
that's where the file is downloaded from.

<!-- TODO: needs human review -->

### Apptainer

[Apptainer](https://apptainer.org), formerly Singularity,
runs containers without needing administrator access,
so it's often what a cluster has instead of Docker.
It only runs on Linux.

Create an environment from an existing image with:

```sh
calkit new apptainer-env --name my-env --image docker://python:3.14
```

or from a definition file with `--path`.
In `calkit.yaml`, these look like:

```yaml
environments:
  my-env:
    kind: apptainer
    image: docker://python:3.14
  my-built-env:
    kind: apptainer
    path: my-env.def
    inputs: # Files the definition file copies in
      - src/solver.c
```

An `image` can also be the path of a `.sif` file in the project.

The image is locked to its digest, or to the content of the definition file
and its `inputs`,
so stages rerun if one of those changes.
Images are kept in `.calkit/local`, which Git ignores,
and built again on each machine that needs them.

Like in a Docker environment, commands run in the project folder, mounted at
`/work`, without your home folder or your shell's variables.
Set `gpus: true` to use NVIDIA GPUs.

### uv

uv can create both _project_ and _venv_ virtual environments.
Project environments are defined by a `pyproject.toml` file,
while venv environments are defined by a `requirements.txt` file.

To create a new uv project environment,
inside a project directory run something like:

```sh
calkit new uv-env -n my-env "polars>=1.0" matplotlib
```

If it's the project's first environment,
this will create a `pyproject.toml` file in the project directory,
and otherwise in `.calkit/envs/my-env/pyproject.toml`.
The path can be controlled with the `--path` option.

<!-- TODO: needs human review -->

Packages given without a version get the latest one, with that as a floor,
e.g., `matplotlib>=3.10`.
To keep the versions an environment already uses,
e.g., when converting one from a `uv-venv`,
give them exactly, e.g., `pandas==2.2.3`.
Passing `--python 3.13` writes a `.python-version` file next to the
`pyproject.toml`, which is what decides the Python version uv uses.
If that file already exists, it must pin the same version.

To create a new uv venv,
simply replace `uv-env` with `uv-venv` in the above command and a
`requirements.txt`
file will be created instead.

```sh
calkit xenv -n my-env python -c "import matplotlib, print(matplotlib.__version__)"
```

If you were to run something like:

```sh
calkit xenv -n my-env python -c "import pandas, print(pandas.__version__)"
```

it would fail,
since `pandas` is not present in the spec file
(`pyproject.toml` or `requirements.txt`).
However, if you add it in there,
calling the above command again will succeed because Calkit
automatically checks or syncs the environment before execution.

<!-- TODO: needs human review -->

#### Extras for particular machines

A uv project environment can install
[extras](https://docs.astral.sh/uv/concepts/projects/dependencies/#optional-dependencies)
of its `pyproject.toml`,
which Calkit passes to both `uv sync` and `uv run`,
so they're installed even when the environment isn't checked first.
An extra can also be meant only for certain machines,
given under `when` with the conditions a [switch](#switch) option takes,
e.g., a PyTorch built for one GPU architecture:

```yaml
environments:
  main:
    kind: uv
    path: pyproject.toml
    extras:
      - plots
      - name: rocm-gfx1201
        when:
          - gpu_arch_is: gfx1201
```

An extra is installed where all of its `when` conditions hold,
and left out elsewhere rather than reported,
since it describes a different machine, not a problem with this one.
Since the stages' results may then depend on which machine ran them,
pin the machine with a [`system` environment](#system) when that matters.

<!-- TODO: needs human review -->

#### Scripts that declare their own

A Python script can say what it needs in a comment block at its top,
known as
[inline script metadata](https://docs.astral.sh/uv/guides/scripts/#declaring-script-dependencies):

```python
# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "matplotlib>=3.10",
# ]
# ///
import matplotlib.pyplot as plt
```

A `python-script` stage with no `environment` runs its script in that
environment with uv, so the script needs no entry under `environments`:

```yaml
pipeline:
  stages:
    plot:
      kind: python-script
      script_path: scripts/plot.py
      outputs:
        - figures/plot.png
```

Calkit locks the script's environment in a file beside it,
e.g., `scripts/plot.py.lock`, which should be committed,
and keeps it up to date when the block changes.
Only the stages whose scripts' blocks changed then rerun,
unlike stages sharing one environment,
which all rerun when anything in it changes.
This needs [uv](https://docs.astral.sh/uv/) installed.

The block has to say which Python it needs with `requires-python`,
since otherwise the lock would only suit the version it was made with.
Within that, the version comes from the nearest `.python-version` file,
in the script's folder or those above it, up to the project's.
A stage whose script has no block, or no `requires-python`,
doesn't run, rather than running in whatever Python this machine has.
Neither can a stage whose script another stage writes,
since there's no lock for it until that stage has run,
so give that one an `environment`.

### venv

A `venv` environment,
which uses Python's built-in `venv` module,
can be used nearly identically to the `uv` example above.
Simply replace `uv-venv` with `venv` in the `calkit new` call.

### Conda

As you might expect,
Conda environments again work nearly identically to `uv-venv` and `venv`
environments.

You can create a new Conda environment with something like:

```sh
calkit new conda-env -n my-conda-env numpy matplotlib --pip pandas
```

Note that in this case, we specified one package, `pandas`, to be
installed from the Python Package Index (PyPI)
with `pip` using the `--pip` option.

The new Conda environment spec will be written to `environment.yml`
by default,
which can be controlled with the `--path` option.

A prefix for the environment can be specified to keep all packages under the
project directory, e.g., by adding `--prefix .conda-envs/my-conda-env`.
If this option is omitted, the environment will become part of Conda's
system-wide collection of environments with a name like
`{project_name}-{env_name}`,
where the project name is added to avoid conflicts.

Similar to other environment types,
any time a command is executed with `calkit xenv`,
this environment will be checked and created or updated as necessary.

Calling:

```sh
calkit xenv -n my-conda-env -- which python
```

will create it.
If you add any dependencies to `environment.yml`,
calling that same command will cause the environment to be rebuilt
before execution,
and an updated `environment-lock.yml` file will be created.
Again this highlights Calkit's declarative design philosophy.
Declare the environment and what command should be executed inside,
and Calkit will handle the rest.

### Julia

[Julia](https://julialang.org/) environments have paths that point to a
`Project.toml` file.
Creating a new Julia environment is similar to creating a Python environment:

```sh
calkit new julia-env \
    --name my-julia-env \
    --path ./envs/my-julia-env/Project.toml \
    --julia 1.11 \
    WaterLily \
    Makie
```

With Julia environments, it's possible to execute a command:

```sh
calkit xenv -n my-julia-env -- -e "println(\"hello world\");"
```

or a script:

```sh
calkit xenv -n my-julia-env -- my_julia_script.jl arg1 arg2
```

Running Julia this was will ensure the global environment is ignored,
meaning you can be sure if it's successful on your machine,
it will be successful on others.

### SLURM

[SLURM](https://slurm.schedmd.com/documentation.html)
is a job scheduler commonly used for high performance computing (HPC).
A SLURM environment can be defined in `calkit.yaml` as follows:

```yaml
environments:
  my-hpc-cluster:
    kind: slurm
    host: hpc.myinstitute.org
```

See the [HPC guide](hpc.md) for how to use SLURM (and PBS) environments in pipeline stages.

<!-- TODO: needs human review -->

### HTCondor

[HTCondor](https://htcondor.org) is a job scheduler for running many
independent jobs, e.g., on the
[OSPool](https://osg-htc.org/services/open_science_pool.html).
An HTCondor environment can be defined in `calkit.yaml` as follows:

```yaml
environments:
  osp:
    kind: htcondor
    host: ap40.uw.osg-htc.org
    default_options:
      - request_cpus=1
      - request_memory=4GB
      - request_disk=10GB
```

See [running on the OSPool](hpc.md#htcondor-and-the-ospool) for how to use
one in pipeline stages.

### System

A `system` environment is the machine as it is,
with nothing built, installed, or isolated by Calkit.
It's an escape hatch for software Calkit doesn't manage,
e.g., a site-wide module system or a hand-built toolchain.

The simplest form is the machine you're on:

```yaml
environments:
  local:
    kind: system
    lock:
      - os
      - python-version
```

Nothing is pinned by default, since opting out of isolation is the whole
point of this kind.
The `lock` property is how a project says which properties of the machine
its results actually depend on.
Locked properties are recorded in the environment's lock file the first
time it's checked.
On a machine where one of them differs, `calkit run` skips the stages
using the environment rather than mixing results from different
machines, until the lock is updated with `calkit update env --lock`.
With `relock: auto`, the lock follows the machine instead, and the
stages rerun.

<!-- AUTO-GENERATED: SYSTEM-LOCK-PROPERTIES:START -->

The properties that can be locked are:

| Property                | Description                                                                                                                                                                                                                                                                                                               |
| ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `os`                    | Operating system name, e.g., 'Linux' or 'Darwin'.                                                                                                                                                                                                                                                                         |
| `os-version`            | Operating system release, e.g., a kernel version.                                                                                                                                                                                                                                                                         |
| `platform`              | Full platform string, which folds in most of the above.                                                                                                                                                                                                                                                                   |
| `machine`               | Machine architecture, e.g., 'x86_64' or 'arm64'.                                                                                                                                                                                                                                                                          |
| `processor`             | Processor name, where the OS reports one.                                                                                                                                                                                                                                                                                 |
| `hostname`              | The machine's name. Pins results to one specific host, but only by name: renaming the machine breaks the pin, and a machine elsewhere with the same name satisfies it. Prefer 'machine-id'.                                                                                                                               |
| `machine-id`            | A stable identifier for the machine itself, read from the platform. Pins results to one specific machine, and unlike 'hostname' survives renaming it. Declaring a 'machine_id' on the environment says where to run, not that results depend on it, so lock this to also keep results from mixing with another machine's. |
| `cpu-count`             | Number of CPUs, which can change what a run produces where results depend on how work was divided.                                                                                                                                                                                                                        |
| `memory-gb`             | Total memory in GB.                                                                                                                                                                                                                                                                                                       |
| `python-version`        | Version of the 'python' on PATH, which is what a system environment's stages run.                                                                                                                                                                                                                                         |
| `calkit-python-version` | Version of the Python running Calkit.                                                                                                                                                                                                                                                                                     |
| `python-implementation` | Python implementation, e.g., 'CPython'.                                                                                                                                                                                                                                                                                   |
| `git-version`           | Installed Git version.                                                                                                                                                                                                                                                                                                    |
| `docker-version`        | Installed Docker version.                                                                                                                                                                                                                                                                                                 |
| `conda-version`         | Installed Conda version.                                                                                                                                                                                                                                                                                                  |
| `mamba-version`         | Installed Mamba version.                                                                                                                                                                                                                                                                                                  |
| `uv-version`            | Installed uv version.                                                                                                                                                                                                                                                                                                     |
| `pixi-version`          | Installed Pixi version.                                                                                                                                                                                                                                                                                                   |
| `julia-version`         | Installed Julia version.                                                                                                                                                                                                                                                                                                  |
| `juliaup-version`       | Installed Juliaup version.                                                                                                                                                                                                                                                                                                |
| `rscript-version`       | Installed Rscript version.                                                                                                                                                                                                                                                                                                |
| `brew-version`          | Installed Homebrew version. macOS only.                                                                                                                                                                                                                                                                                   |

Any app's version can be locked too, as `<app>-version`, e.g., `gcc-version`.
A version is recorded as its number up to the patch part,
e.g., `27.3.1` from `Docker version 27.3.1, build ce12230`,
or `6.8.0` from a Linux kernel release `6.8.0-45-generic`.
Any version can end in `-major` or `-minor` to lock only those parts,
e.g., `python-version-minor` records `3.12` for Python 3.12.8,
so only a move to another minor version counts as a change.
`-patch` is the same as no ending, and `-full` keeps a suffix attached to
the number, e.g., `11.4.0-1ubuntu1~22.04` for Ubuntu's GCC 11.4.0.

Run `calkit describe system` to see what these are on the machine you're on.

<!-- AUTO-GENERATED: SYSTEM-LOCK-PROPERTIES:END -->

The built-in `_system` environment is shorthand for this kind
on `localhost` with nothing locked.

<!-- TODO: needs human review -->

Since nothing is locked, a Python, R, or Julia script or notebook run with
`_system` gets whatever version and packages each machine has installed,
so Calkit warns about such a stage.
Give it an environment of its own instead, e.g., with `calkit new uv-env`.

#### Following the machine, or staying on one

Every stage using an environment depends on its lock file,
so `relock` decides what happens to those stages when the lock and the
machine disagree.

With `relock: auto`, results follow the machine.
A change to a locked property rewrites the lock,
so `calkit status` lists the stages using the environment as out of date,
and `calkit run` reruns them.
This suits results that depend on the version of a tool Calkit doesn't
manage, e.g., a compiler from a site-wide module system:

```yaml
environments:
  local:
    kind: system
    lock:
      - gcc-version
    relock: auto
```

Upgrading GCC, or moving to a machine with a different version of it,
reruns the stages that use `local`.

With the default, `relock: manual`, results stay with the machine that
made them, which suits benchmarks:

```yaml
environments:
  bench-machine:
    kind: system
    lock:
      - os
      - machine
      - processor
      - cpu-count
      - memory-gb
```

On another machine, stages that are up to date stay up to date,
and ones that need to run are skipped.
`calkit status` keeps listing those as out of date,
saying they can't run on this machine,
until they run on the locked machine,
or until `calkit update env -n bench-machine --lock` makes this machine
the locked one,
which puts every stage using the environment out of date at once.
Either way, results from two machines are never mixed.

The lock is written the first time the environment is checked,
so check it on the machine results should come from and commit the lock
file.
Otherwise, whichever machine checks it first becomes the locked one.
A property added to `lock` later is recorded from the first machine that
matches the rest of the lock,
putting every stage using it out of date,
like adding a dependency to a package spec keeps the versions already
locked.
On a machine that doesn't match, it's a mismatch like any other.
To keep a stage's results no matter where the project runs,
freeze the stage with `frozen: true`.

#### Requirements

A `system` environment can also declare
[requirements](requirements.md)---what has to be true of that machine
before stages run on it:

```yaml
environments:
  cluster:
    kind: system
    host: hpc.example.edu
    requirements:
      - kind: cpu-count
        min: 16
      - julia>=1.10
    lock:
      - cpu-count
      - julia-version
```

`requirements` and `lock` answer different questions,
which is why a property can appear in both.
A requirement is a precondition: on a machine that doesn't meet it,
the stages using the environment are skipped, and `calkit status` says
what was found and what was needed.
A lock pins a value results depend on: the first value seen is
recorded, and a machine with a different one skips those stages too,
unless the lock is updated or set to follow the machine.
So the example above means "don't run on fewer than 16 CPUs,"
and separately "don't mix results from machines with different numbers
of CPUs."

If you don't care what a property is but do care that it stays the
same, lock it and leave it out of `requirements`.
A requirement that constrains nothing is rejected, since it asserts
nothing.

Requirements are checked _on the machine the environment names_.
For a host that isn't this one, that means an app is looked for on that
host's `PATH`, a variable is read from the shell a login gets there, and
a `setup` requirement's `check_command` runs there.
Nothing is offered as a fix in that case---installing something on
another machine belongs to whoever administers it---so Calkit reports
what was missing and where.
Checking a requirement about the machine itself, like `cpu-count`, needs
Calkit installed on that host, since that's what reports its properties.

The project's own top-level `requirements` describe the host you're
driving from, which is the `_system` environment.
They're checked on every `calkit run`, wherever stages end up running,
because that machine still has to be able to drive the pipeline.

#### Running on another machine

A `system` environment's `host` names the machine the work belongs on.
SSH is how a machine is reached, not a kind of environment in its own
right, so there's no separate `ssh` kind:
if `host` names the machine you're on, the stage runs right there,
and otherwise Calkit connects over `ssh` and copies files with `scp`.
This is useful, e.g., for offloading work to a cluster login node
or a cloud VM with a more powerful GPU.

It is assumed that dependencies on the other machine are managed
separately, unless you pair it with an inner environment (see below).

```yaml
environments:
  cluster:
    kind: system
    host: "10.225.22.25"
```

The host is the only thing you have to declare.
Everything else has a sensible default:

- `user` is left to SSH, which resolves it from `~/.ssh/config` or falls
  back to your current account.
  Repeating it here would only be a second place for it to be wrong.
- `wdir`---the project's _workspace_ on that machine, a clone of the
  project and the directory stages run in---defaults to
  `~/.calkit/workspaces/<hub>/<owner>/<name>`.
  A relative path is taken from the connecting user's home directory.
  It's qualified by hub and owner because a host is shared: two projects
  named `example-ssh` from different owners are different projects.
  It's hidden because Calkit checks the workspace out with `--force`, so
  it must not look like somewhere you'd keep your own work.
- `ssh_key` is left to SSH and its agent.
  If a particular host needs a particular key, that belongs in
  `~/.ssh/config`, which already answers "which key for which host"
  and is where people look for it.
  The field is for cases where that isn't available, such as CI
  dropping a key at a known path.

So the fuller form, if you do need to be explicit, is:

```yaml
environments:
  cluster:
    kind: system
    host: "10.225.22.25"
    user: my-user-name
    wdir: /home/my-user-name/calkit/example
    ssh_key: ~/.ssh/id_ed25519
```

#### Getting set up

Check that the host is actually reachable before running anything:

```sh
calkit check env -n cluster
```

`calkit run` does the same check for every environment in the pipeline, so
you don't have to remember to.
Either way it connects without allowing a password prompt, so an
unauthorized key is reported now rather than hanging halfway through a
pipeline.

In a terminal, that check walks you through whatever is missing, asking
before each step:

- Any environment variable the definition refers to, such as a host
  written as `${CK_SSH_HOST}`, is prompted for and saved to `.env`, so
  it's only asked once.
  `.env` is added to `.gitignore` if it isn't already.
- If you have no SSH key, it offers to create one (`ed25519`, no
  passphrase, so stages can run unattended).
- If this machine isn't authorized on the host yet, it offers to run
  `ssh-copy-id`, then re-checks rather than assuming it worked.
- If Calkit isn't installed on the host, it offers to install it there.
  That's needed to activate an inner environment or to read the machine's
  properties for a `lock`.

Nothing happens without you agreeing to it, since creating a key and
authorizing a machine both change things outside the project.

Without a terminal---in CI, say---none of this is attempted, because
there's nobody to answer.
It fails instead with the exact commands to run, e.g.:

```sh
ssh-copy-id -i ~/.ssh/id_ed25519 my-user-name@10.225.22.25
ssh my-user-name@10.225.22.25 'curl -LsSf install.calkit.org | sh'
```

To execute a command in this environment, we can add a stage like this
to our pipeline in `calkit.yaml`:

```yaml
pipeline:
  stages:
    run-simulation:
      kind: shell-script
      environment: cluster
      script_path: script.sh
      outputs:
        - results
```

#### How the workspace is kept in sync

Notice that nothing above says which files to copy back and forth, and
nothing in the compiled pipeline does either.
Calkit works it out, because a list of paths written down anywhere is a
list that can fall behind the pipeline---at which point the stage quietly
runs against stale inputs, which is the failure you'd least want here.

Before the command runs, Calkit captures your working tree---including
edits you haven't committed---as a Git snapshot, pushes it straight to the
workspace, and checks it out there detached.
No branch is created on either side, so several people (or several clones)
can share one workspace without their branch names colliding, and cleaning
up afterwards is a single reserved namespace rather than a set of names
someone has to recognize.
Data that DVC tracks is ignored by Git, so it can't ride along in the
snapshot.
It travels through the workspace's own DVC cache instead, which Calkit
addresses as a DVC remote: only the objects the workspace is missing cross
the wire, deduplicated by content.

Afterwards, the workspace is asked what the run produced---anything it
reports as changed or newly appeared since the snapshot it was given---and
that is what comes back.
`dvc.lock` is deliberately never carried back: your DVC writes its own
from what it hashes locally.

The workspace is reused between runs, which is what keeps environments,
the DVC cache, and the Git history warm---a fresh one would rebuild all
three every time.
Because it's a single checkout at a single commit, a run holds a lock on
it, and a second run that wants the same workspace is told who has it
rather than checking out over them.
The lock sits beside the workspace, not inside it, and is released once a
run's outputs have been collected; if the run is interrupted while the
remote job is still going, the lock stays, because the workspace really is
still busy.

One consequence worth knowing: if the project changes locally while a stage
is running elsewhere, Calkit refuses to collect the results rather than
recording them.
DVC hashes a stage's dependencies from your local files once the command
returns, so recording a result in that situation would write a `dvc.lock`
pairing inputs that were never used with outputs they never produced---and
unlike a stale stage, which simply reruns, a lock file like that goes on
looking up to date indefinitely.

`lock` works the same way here as it does locally, except that the
properties recorded are the _host's_---what a stage's results depend on is
the machine it actually ran on.
Calkit reads them from that machine when the environment is checked, which
means Calkit has to be installed there.
It already is if you pair the environment with a runtime (see below), since
that's what activates the inner environment on the far end.

#### Pairing with a runtime

Because a `system` environment says _where_ a stage runs rather than what
it runs in, it can wrap another environment the same way a SLURM
environment can, using the composite `<outer>:<inner>` syntax:

```yaml
pipeline:
  stages:
    simulate:
      kind: python-script
      environment: cluster:py
      script_path: simulate.py
```

Calkit dispatches to `cluster` first, then activates the `py` environment
once there, so the workspace on that machine needs both Calkit and the
project.

### MATLAB

<!-- TODO: needs human review -->

A `matlab` environment says which MATLAB release a project runs with,
which products, e.g., toolboxes, it needs,
as a [`matlab` requirement](requirements.md#matlab) does,
and which packages and folders of the project go on MATLAB's path.
Create one with:

```sh
calkit new matlab-env chebfun -r R2025b -p "Optimization Toolbox" \
    --add-path src
```

which adds it to `calkit.yaml`:

```yaml
# In calkit.yaml
environments:
  matlab:
    kind: matlab
    release: R2025b
    products:
      - Optimization Toolbox
      - Statistics and Machine Learning Toolbox
    add_path:
      - path: src
        exclude: [old]
      - submodules/other-project
    packages:
      - chebfun
      - cvx@2.2.2
      - someone/their-toolbox
      - mip-org/labs/openflash@a40fbb763cc15d4eab02fc63f61d02a4fbe869d3
    channels:
      - mip-org/labs

pipeline:
  stages:
    my-matlab-script:
      kind: matlab-script
      script_path: scripts/run_sim.m
      environment: matlab
      outputs:
        - results/sim-results.mat
```

<!-- TODO: needs human review -->

The project's own folders, e.g., its code or a Git submodule,
go in `add_path`,
so it needs no script adding them to the path.
Each goes on with its subfolders, as MATLAB's `genpath` adds them,
except those in `exclude`,
which are folder names at any depth, as in mip,
or paths under it if they have a slash, e.g., `tests` or `src/old`.
One with `recursive: false` goes on without its subfolders.

A stage can put more folders on the path with its own `matlab_path`,
relative to its `wdir`, e.g., its tests' helpers:

```yaml
# In calkit.yaml
pipeline:
  stages:
    run-tests:
      kind: matlab-script
      script_path: tests/run_all.m
      environment: matlab
      matlab_path: tests
```

They go before the environment's,
so one of their functions wins over another with the same name.
With `env_add_path: replace`, they're used instead of the environment's,
and with `ignore`, the environment's are never used.

Packages come from [mip](https://mip.sh)'s core channel first,
then those in `channels`.
One written as `owner/repo` comes from a GitHub repository
that publishes its own mip package.
One pinned to a commit, i.e., `@` and a full commit hash,
is installed from its source at that commit.
Owners mip reserves for other sources, e.g., `fex/` for File Exchange,
aren't supported yet.

Calkit locks the release, the products, the folders,
and the exact version of every package into
`.calkit/env-locks/matlab.json`,
so stages using the environment rerun when any of them change.
Packages are downloaded once into `~/.calkit/mip`,
shared by every project on this machine,
and put on MATLAB's path when a stage runs,
so MATLAB's own saved path is left alone.

Calkit finds MATLAB where it's usually installed,
even if it's not on the PATH.
If the release or a product isn't installed,
`calkit check env` offers to install it with MathWorks'
[`mpm`](https://www.mathworks.com/help/install/ug/mpminstall.html),
and otherwise says the command that does.
A new release still needs activating with your license.
Without `release`, the environment runs with the MATLAB on the PATH,
whose release isn't locked.
On GitHub Actions, Calkit's action sets up the release and products
with MathWorks'
[`setup-matlab`](https://github.com/matlab-actions/setup-matlab),
and runs MATLAB with its batch licensing.

<!-- TODO: needs human review -->

`release` can allow more than one release instead,
with comparisons joined by commas, e.g., `">=R2024b,<R2026a"`,
or a list of releases or ranges, any of which will do.
The lock still pins one:
the newest allowed that's installed, else the newest allowed,
which other machines then run with.
Relocking, e.g., after adding a package, keeps that release
while `release` allows it.
To move to another, e.g., the one installed on your machine
when picking up someone else's project,
run `calkit update env -n matlab --lock`,
which locks the newest one allowed that's installed.

<!-- TODO: needs human review -->

To open MATLAB, or run it with its own command-line options,
with the environment's release and path outside the pipeline,
use `calkit xenv`:

```sh
calkit xenv -n matlab -- matlab
calkit xenv -n matlab -- matlab -batch "explore"
```

### Octave

<!-- TODO: needs human review -->

An `octave` environment runs MATLAB code with
[GNU Octave](https://octave.org),
at a locked version, with packages from
[Octave's package index](https://gnu-octave.github.io/packages/).
Create one with:

```sh
calkit new octave-env signal statistics --octave 10.3.0
```

which adds it to `calkit.yaml`,
where it can also list the project's folders as `add_path`,
as a `matlab` environment does:

```yaml
# In calkit.yaml
environments:
  octave:
    kind: octave
    octave: 10.3.0
    packages:
      - signal
      - statistics@1.8.2
    add_path:
      - src
```

Calkit locks the Octave version and the version and hash of every package,
picking the newest that works with that Octave,
into `.calkit/env-locks/octave.json`.
Packages are downloaded once into `~/.calkit/octave`,
built for the Octave version that runs them,
and loaded when a stage runs.
The same `matlab-script` and `matlab-command` stages run in it.

<!-- TODO: needs human review -->

`calkit xenv -n octave -- octave` opens Octave with its packages loaded.

If the Octave version isn't installed,
`calkit check env` offers to install it from conda-forge with pixi,
along with the compilers packages with compiled parts need,
into `~/.calkit/octave`.
On Windows, where conda-forge doesn't build Octave,
install it from the Octave website.

### MATLAB in Docker

A `matlab-docker` environment builds a Docker image from MathWorks' MATLAB
image, based on its `version` and `products`.
A `MATLAB_LICENSE_SERVER` environmental variable must be set so the
container can properly contact a license server.
This can be done with:

```sh
calkit set-env-var MATLAB_LICENSE_SERVER <XXXX@some.server.edu>
```

Note that environmental variables set this way will be ignored by Git,
and so will need to be set on each new machine on which the project is to
be run.

```yaml
# In calkit.yaml
environments:
  my-matlab-2024b:
    kind: matlab-docker
    version: R2024b
    products:
      - Simulink
      - Global_Optimization_Toolbox
      - Parallel_Computing_Toolbox
```

### Pixi

Pixi environments typically have the path `pixi.toml`:

```yaml
environments:
  my-pixi:
    kind: pixi
    path: pixi.toml
```

### Nix

Calkit supports [Nix](https://nixos.org/) environments via
[flakes](https://nixos.wiki/wiki/Flakes).
Reproducibility comes from `flake.lock`, which pins every input (including
`nixpkgs`) to an exact revision. Calkit tracks `flake.lock` as a DVC
dependency, so pipeline stages re-run when the environment changes.

Create one with:

```sh
calkit new nix-env --name my-nix-env python3 R uv
```

In `calkit.yaml`:

```yaml
environments:
  my-nix-env:
    kind: nix
    path: flake.nix
```

Projects can contain multiple Nix envs. The first one lands at the repo
root (`flake.nix`); subsequent ones get nested under
`.calkit/envs/{name}/flake.nix` so each env has its own independent
`flake.lock`. You can override the path with `--path` if you want a
different layout.

To enter a specific dev shell from the flake (instead of the default),
set `shell`:

```yaml
environments:
  my-nix-env:
    kind: nix
    path: envs/my-nix-env/flake.nix
    shell: r-shell
```

Run a command in a Nix environment:

```sh
calkit xenv -n my-nix-env -- python --version
```

Add more packages to an existing Nix env (this edits the flake's
`packages = with pkgs; [ ... ]` list, refreshes `flake.lock`, and commits):

```sh
calkit update env --name my-nix-env --add-package R --add-package polars
```

On Linux and macOS, install Nix with `calkit install nix` — this runs the
[Determinate Systems installer](https://install.determinate.systems),
which enables flakes by default. Nix is not supported natively on
Windows; run Calkit inside
[WSL2](https://learn.microsoft.com/en-us/windows/wsl/install) and install
Nix there.

Calkit itself is also available as a flake — see
[Nix in the installation guide](installation.md#nix) to add the Calkit
CLI to your own Nix environments via `inputs.calkit.url =
"github:calkit/calkit"`.

<!-- TODO: needs human review -->

### TeX Live

A `texlive` environment builds LaTeX documents without Docker or a TeX
installation of your own.
Calkit downloads the TeX Live packages the environment needs, once per
computer, into `~/.calkit/texlive`, and every project that uses the same
packages shares them.
Create one with `calkit new texlive-env`, e.g.:

```sh
calkit new texlive-env siunitx booktabs
```

which adds this to `calkit.yaml`:

```yaml
environments:
  tex:
    kind: texlive
    release: 2025
    packages:
      - siunitx
      - booktabs
```

Every TeX Live environment has pdfLaTeX, LuaLaTeX, latexmk, BibTeX,
makeindex, and latexdiff, for `calkit latex diff`,
and one whose document uses biblatex gets Biber with it.
List any other [TeX Live packages](https://ctan.org/) the document uses
under `packages`, or leave them out:
when `calkit latex build -e tex` or a LaTeX stage finds the document
needs a package the environment doesn't have,
Calkit adds it to the environment's lock for you,
so `packages` stays as you wrote it.

<!-- TODO: needs human review -->

Before compiling, Calkit reads the document and the classes and packages
it loads from the project, e.g., a journal's class, for the packages they
need, including babel's and polyglossia's languages and their hyphenation
patterns.
While compiling, it adds whatever the log says is missing,
e.g., a font's metrics, outlines, or encoding,
and compiles again until nothing new is,
so a new document usually builds the first time.

Packages come from a past TeX Live release, 2025 by default, whose
packages never change, so the lock Calkit writes to
`.calkit/env-locks/tex.json` means the same TeX on every computer, years
later.
The lock covers macOS, Linux, and Windows at once.
`calkit new texlive-env` writes the release out, so the environment only
moves to a newer one when you change `release`.
Without `release`, an environment uses Calkit's default, which a newer
version of Calkit may change the next time it's locked.
To drop packages a document no longer needs, delete the lock;
the next build adds back the ones it still uses.

<!-- TODO: needs human review -->

For Markdown built into a PDF, e.g., a Markdown stage's `pdf`,
add `pandoc: true` to the environment for Calkit's default version,
or a version in quotes, e.g., `pandoc: "3.12"`,
since YAML reads `3.10` as the number 3.1.
`calkit new texlive-env --pandoc 3.12` writes one out.
Calkit downloads that pandoc release once into `~/.calkit/texlive`,
checks it against the SHA-256 the lock pins,
and puts it among the environment's programs,
so neither pandoc nor TeX has to be installed on your machine.
`calkit new markdown-stage --pdf`, and Add PDF export on the hub,
add pandoc to the project's TeX Live environment, or create one with it.

Run any TeX program in it with `calkit xenv`, e.g.:

```sh
calkit xenv -n tex -- latexmk -lualatex paper.tex
```

<!-- TODO: needs human review -->

In VS Code, `calkit update vscode-config` and `calkit update devcontainer`
set up LaTeX Workshop to build each document in the environment its stage
uses, the same way the pipeline does, rather than in Docker.

To download TeX Live's base packages ahead of time, e.g., when setting up a
computer or a container image, run:

```sh
calkit latex warm-cache
```

Calkit's dev container image comes with them, so a new container's first
build is quicker.

The environment only sees fonts from TeX Live packages, not those
installed on your computer, so a document builds the same everywhere.

<!-- TODO: needs human review -->

The standard PostScript fonts, e.g., Helvetica from `\usepackage{helvet}`
or Times from `\usepackage{mathptmx}`, are mapped to their URW outlines as
a full TeX Live maps them, so the PDF embeds them rather than bitmaps.
Their packages, e.g., `helvetic`, bring the map and encoding that needs,
from `texlive-scripts` and `dvips`.

A LaTeX stage or `calkit latex build` set up for XeLaTeX, e.g., with
`-xelatex` in `latexmk_args` or `$pdf_mode = 5` in its latexmkrc, adds
`xetex` to the lock.
One that makes its PDF through DVI with dvipdfmx or dvips gets that too,
while Ghostscript's `dvipdf` and `ps2pdf`, latexmk's defaults for those
modes, come from your computer.
To run XeLaTeX with `calkit xenv`, add `xetex` to `packages`.
On Linux and Windows it finds the environment's fonts by name, e.g.,
`\setmainfont{TeX Gyre Termes}`.
On macOS, as with MacTeX, it finds them by file name instead, e.g.,
`\setmainfont{texgyretermes-regular.otf}`, and it also sees the fonts
installed on your computer.
On Linux, XeLaTeX needs the system's fontconfig library, which desktop
Linux distributions include.
With XeLaTeX or LuaLaTeX, a font loaded by file name gets its TeX Live
package added to the lock.
One loaded by name doesn't, so add its package, e.g., `tex-gyre`, to
`packages`.

<!-- TODO: needs human review -->

#### Using TeX from Python, e.g., for Matplotlib

Matplotlib's `text.usetex`, and other tools that run LaTeX, need TeX's
programs.
Rather than installing TeX on every computer,
add a TeX Live environment to the one your scripts run in with `with`:

```yaml
environments:
  tex:
    kind: texlive
    release: 2025
  py:
    kind: uv
    path: pyproject.toml
    with:
      - tex
```

If `py` has Matplotlib, Calkit adds the packages its usetex needs,
e.g., `cm-super` and `dvipng`, to `tex`'s lock,
as it does for a document's packages.
Others, e.g., for a font set in `text.latex.preamble`,
go in `tex`'s `packages`.
Commands in `py`, including its pipeline stages and the notebooks Calkit
executes, then find TeX Live's programs after the environment's own and
before anything installed on the computer,
and a change to `tex`'s lock reruns the stages that use `py`.

Matplotlib keeps what it gets from TeX and the list of fonts it found in
a folder for each pair of environments, under `~/.calkit/composed`,
rather than in `~/.matplotlib`,
so a figure can't come from another project's TeX.
Settings in `~/.matplotlib/matplotlibrc` don't apply either,
so put them in a `matplotlibrc` in the folder a stage runs in,
e.g., the project's.
The first figure in a new environment waits while Matplotlib lists the
computer's fonts, which can take a while.
A variable you set for the project, in `env_vars` in `calkit.yaml` or in
`.env`, e.g., `MPLCONFIGDIR` or `TEXINPUTS`, keeps your value.

TeX Live packages also have fonts Matplotlib can use without usetex,
e.g., `arimo`, which has the same letter widths as Arial,
and `cm-unicode`, for Computer Modern:

```yaml
# matplotlibrc
font.family: CMU Serif
mathtext.fontset: cm
```

so a figure doesn't quietly change to another font on a computer without
the one it names.
Matplotlib finds them through fontconfig, which most Linux systems have,
and macOS has with Homebrew's `fontconfig`, but Windows doesn't.
Fontconfig still finds the fonts installed on your computer too,
so programs that look fonts up through it, e.g., R's and Julia's plotting
on Linux, keep finding the ones they used before.

<!-- TODO: needs human review -->

When Matplotlib can't find a font, it draws with another and only prints a
warning, which is easy to miss.
`calkit run` repeats it at the end for each stage that printed one,
whether the font was named in a `matplotlibrc` or in a script.
It can't catch what Matplotlib doesn't print:
a script that turns off or redirects Matplotlib's logging,
or a list like `font.sans-serif: Arial, DejaVu Sans`,
which goes to DejaVu Sans without a warning when Arial is missing.
Nor does it look at scripts run outside `calkit run`, e.g., with
`calkit xenv`.

Only `uv`, `uv-venv`, `venv`, `conda`, `pixi`, `julia`, `renv`, `npm`,
and `bun` environments can have another composed into them with `with`,
and only one TeX Live environment each.

<!-- TODO: needs human review -->

The Jupyter kernel Calkit registers for `py`,
e.g., when you select `py` for a notebook in VS Code or JupyterLab,
gets TeX Live's programs too,
ahead of everything on the editor's PATH.
It keeps the TeX Live environment it got when it was registered,
so after changing `tex`, select `py` again,
or run `calkit nb check-kernel -e py`.

### R

R environments can be managed with Conda, Pixi, or `renv` (recommended).
The env spec path for an renv environment is typically a `DESCRIPTION` file.

```yaml
environments:
  r:
    kind: renv
    path: DESCRIPTION
```

The imports inside `DESCRIPTION` are used to create and sync the environment:

```
Package: CalkitProject
Version: 0.0.1
Title: Auto-generated R environment
Imports: tidyverse
```

<!-- TODO: needs human review -->

Calkit runs the environment with the version of R it was locked with,
so it's the same on every machine.
If that version, i.e., its minor version, isn't installed,
Calkit offers to install it in your own folder,
leaving any R you already have alone.
To use another version, set `r`, e.g., `r: "4.5"`,
and the lock file is updated to match.

<!-- TODO: needs human review -->

### JavaScript (npm and Bun)

An `npm` or `bun` environment holds JavaScript packages,
e.g., the Mermaid CLI for drawing diagrams without Docker.
Create one with `calkit new npm-env` or `calkit new bun-env`, e.g.:

```sh
calkit new npm-env -n mermaid @mermaid-js/mermaid-cli
```

which adds this to `calkit.yaml`:

```yaml
environments:
  mermaid:
    kind: npm
    path: package.json
```

The `package.json` goes in the project directory,
where scripts anywhere in the project find its packages,
unless another environment already uses that one,
in which case it goes in `.calkit/envs/mermaid/package.json`,
or wherever you choose with `--path`.
Packages are installed in `node_modules` beside it,
which Git ignores,
and locked in `package-lock.json`, or `bun.lock` for Bun,
which covers every platform at once.
Packages given without a version get the latest one,
allowing newer versions with the same major version, e.g., `^12.2.0`.
Edit `package.json` to change them,
and the environment is updated before the next command that runs in it.

Run the packages' programs with `calkit xenv`, e.g.:

```sh
calkit xenv -n mermaid -- mmdc -i diagram.mmd -o diagram.pdf
```

or in a pipeline stage,
e.g., a [`mermaid-export`](pipeline/index.md#mermaid-export) one,
or a `command` stage for anything else.

The packages' programs come first on `PATH`,
and scripts anywhere in the project can import the packages,
with `import` or `require`,
though Bun can't find scoped packages, e.g., `@mermaid-js/mermaid-cli`,
from a script outside the `package.json`'s folder.
A script can only import packages in the environment,
so it can't run with versions that aren't locked,
though Node finds those in a `node_modules` folder above the script first,
so a script at the project root sees a root environment's packages
when run in another.

An `npm` environment needs Node.js, which comes with npm,
and runs JavaScript with it.
A `bun` environment needs only [Bun](https://bun.com/),
which is a single program that installs packages and also runs them,
including those written for Node,
so Node doesn't need to be installed.
If either is missing, Calkit offers to install it.

A [TeX Live environment](#tex-live) can be composed into one with `with`,
e.g., for the fonts of a paper,
which the Mermaid CLI finds through fontconfig on Linux,
but not on macOS or Windows, where Chrome, which it draws with,
doesn't use fontconfig.

## System environments

A `system` environment runs things on the machine as it is, with nothing
built, installed, or isolated.
It's the escape hatch for software Calkit doesn't manage, e.g., a site-wide
module system or a hand-built toolchain.

Nothing about the machine is pinned by default, since opting out of
isolation is the point of this kind.
`lock` is how a project says which properties its results actually depend
on:

```yaml
environments:
  cluster:
    kind: system
    host: gpu-node-1.example.edu
    lock:
      - os
      - julia-version
```

Locked properties are written to the environment's lock file, which stages
depend on, the first time the environment is checked.
On a machine where one of them differs, the lock is left alone, so
results already computed stay current, and stages that need to run are
skipped there rather than mixing in results from a different machine.
Run `calkit update env -n NAME --lock` to make the new machine the one
results come from, or set `relock: auto` for the lock to follow whichever
machine runs the stages.
Locking a property the machine can't supply, e.g., a tool that isn't
installed, is an error rather than a recorded null---a stage that claims to
be pinned to something it isn't is worse than one that pins nothing.

<!-- prettier-ignore -->
!!! note
    The properties available to `lock` are a fixed set, so editors can offer
    them and a typo is reported rather than silently locking nothing. See
    the `system` entry in the reference below for the full list.

## Running a project on more than one machine

A project often runs on more than one machine, e.g., a laptop for the
paper and a cluster for the simulations.
These settings decide what happens where:

- `requirements` on a stage or an environment say what a machine needs
  for it to run there.
  Elsewhere, its stages are skipped and keep their outputs, so the rest
  of the pipeline still runs
  (see [requirements](requirements.md#requirements-of-a-stage-or-an-environment)).
- A `switch` environment picks one of several environments by machine,
  e.g., a SLURM cluster where `sbatch` exists and this machine otherwise,
  without rerunning stages when the project moves between them.
- `lock` on a `system` environment records the machine properties
  results depend on.
  A machine that differs doesn't rerun those stages unless the lock is
  updated, or set to follow the machine with `relock: auto`.
- Lock files for `uv-venv`, `venv` and `conda` environments are written
  for every platform at once where possible, with the same package
  versions where each platform has them, so a collaborator on another
  operating system installs from them rather than relocking.
  Changing the spec relocks every platform, and a machine updates its
  environment to match its lock the next time it's checked.
  Which spec the locks came from is recorded in
  `.calkit/env-spec-hashes.json`, which is committed along with them. <!-- TODO: needs human review -->
  So `calkit status` reports stages using the environment as stale when
  its spec changed since, even with `--no-env-check`.
  Comments, blank lines, and line endings aren't changes, but reordering
  a list in the spec, e.g., its dependencies, is.

`calkit status` says which stages can't run on the current machine and
why.

<!-- AUTO-GENERATED: ENV-KINDS:START -->

### Environment kind reference

Environment definitions belong in the `environments` section of `calkit.yaml`.

#### `apptainer`

Model class: `ApptainerEnvironment`

| Parameter   | Type                     | Required | Description                                                                                                                                                                             |
| ----------- | ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['apptainer']     | yes      | What kind of environment this is.                                                                                                                                                       |
| inputs      | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it. |
| path        | str                      | no       | Path to a definition file to build the image from.                                                                                                                                      |
| image       | str                      | no       | Image to run in, e.g., 'docker://python:3.14', or the path of a '.sif' file in the project. One from a 'docker://' or 'oras://' registry is locked to its digest.                       |
| build_args  | list[str]                | no       | Extra arguments passed to 'apptainer build'.                                                                                                                                            |
| shell       | Literal['bash'\|'sh']    | no       | Shell used to run commands in the image.                                                                                                                                                |
| wdir        | str                      | no       | Where the project is mounted in the container. Defaults to '/work'.                                                                                                                     |
| env_vars    | dict[str, str]           | no       | Environmental variables to set in the container.                                                                                                                                        |
| gpus        | bool                     | no       | Whether to make NVIDIA GPUs available in the container.                                                                                                                                 |
| args        | list[str]                | no       | Extra arguments passed to 'apptainer exec'.                                                                                                                                             |
| description | str                      | no       | A description of the environment.                                                                                                                                                       |

#### `bun`

Model class: `BunEnvironment`

| Parameter   | Type                     | Required | Description                                                                                                                                                                             |
| ----------- | ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['bun']           | yes      | What kind of environment this is.                                                                                                                                                       |
| inputs      | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it. |
| with        | list[str]                | no       | Names of TeX Live environments whose programs this one's commands also get, e.g., for Matplotlib's usetex. They come after this environment's own on PATH and before the system's.      |
| path        | str                      | yes      | Path to the package.json. Packages are installed in node_modules beside it, and locked in bun.lock. Commands run JavaScript with Bun, including those written for Node.                 |
| description | str                      | no       | A description of the environment.                                                                                                                                                       |

#### `conda`

Model class: `CondaEnvironment`

| Parameter   | Type                     | Required | Description                                                                                                                                                                             |
| ----------- | ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['conda']         | yes      | What kind of environment this is.                                                                                                                                                       |
| inputs      | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it. |
| with        | list[str]                | no       | Names of TeX Live environments whose programs this one's commands also get, e.g., for Matplotlib's usetex. They come after this environment's own on PATH and before the system's.      |
| path        | str                      | yes      | Path to the Conda environment YAML file.                                                                                                                                                |
| prefix      | str                      | no       | Path at which to create the environment.                                                                                                                                                |
| description | str                      | no       | A description of the environment.                                                                                                                                                       |

#### `docker`

Model class: `DockerEnvironment`

| Parameter       | Type                           | Required | Description                                                                                                                                                                                                                                                         |
| --------------- | ------------------------------ | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind            | Literal['docker']              | yes      | What kind of environment this is.                                                                                                                                                                                                                                   |
| inputs          | list[str \| EnvVarInput]       | no       | Files added to the container as dependencies. Their checksums are recorded in the environment's lock file, so editing one rebuilds the image and reruns the stages that use it.                                                                                     |
| path            | str                            | no       | Path to the Dockerfile. Optional, since Docker environments can be defined purely by an image.                                                                                                                                                                      |
| image           | str                            | no       | Name of the Docker image. Optional for an environment with a Dockerfile, which is named after the project and environment it belongs to, e.g., 'someone/some-project.my-env'. Required for one defined purely by an image.                                          |
| registry        | str                            | no       | Registry prefix images built from this environment's Dockerfile are pushed to and pulled from, e.g., 'ghcr.io/someone/some-project', or 'ghcr.io' for the project's own namespace in the GitHub Container Registry. Images are kept local if this is unset or null. |
| build_platforms | list[str]                      | no       | Platforms to build the image for, e.g., ['linux/amd64', 'linux/arm64'], as opposed to 'platform', which is the one it's pulled and run as. Building for more than one requires a registry, since a multi-platform image can only be kept in one.                    |
| layers          | list[str]                      | no       | Predefined layers to add to the generated Dockerfile.                                                                                                                                                                                                               |
| shell           | Literal['bash'\|'sh']          | no       | Shell used to run commands in the image.                                                                                                                                                                                                                            |
| command_mode    | Literal['shell'\|'entrypoint'] | no       | Whether commands run through a shell or the image's entrypoint.                                                                                                                                                                                                     |
| platform        | str                            | no       | Platform to run as, e.g., 'linux/amd64'.                                                                                                                                                                                                                            |
| wdir            | str                            | no       | Working directory inside the container. Defaults to '/work'.                                                                                                                                                                                                        |
| user            | str                            | no       | User to run the container as. Defaults to the host user.                                                                                                                                                                                                            |
| env_vars        | dict[str, str]                 | no       | Environmental variables to set in the container.                                                                                                                                                                                                                    |
| ports           | list[str]                      | no       | Ports to expose, e.g., '8080:80'.                                                                                                                                                                                                                                   |
| gpus            | str                            | no       | GPUs to make available, passed to 'docker run --gpus'.                                                                                                                                                                                                              |
| args            | list[str]                      | no       | Extra arguments passed to 'docker run'.                                                                                                                                                                                                                             |
| jupyter_kernel  | str                            | no       | Name of the Jupyter kernel inside the image, used when executing notebooks with 'calkit nb execute'. Defaults to 'python3', or 'ir' for R images.                                                                                                                   |
| description     | str                            | no       | A description of the environment.                                                                                                                                                                                                                                   |

#### `htcondor`

Model class: `HTCondorEnvironment`

| Parameter           | Type                                                                                                                                                                                                  | Required | Description                                                                                                                                                                                                       |
| ------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind                | Literal['htcondor']                                                                                                                                                                                   | yes      | What kind of environment this is.                                                                                                                                                                                 |
| inputs              | list[str \| EnvVarInput]                                                                                                                                                                              | no       | Files in the project that 'default_setup' reads, e.g., a setup script it sources. Sent with every job, and added as an input to every stage using this environment, so editing one reruns them.                   |
| host                | str                                                                                                                                                                                                   | no       | Host on which to submit jobs, i.e., the access point, over SSH if not localhost.                                                                                                                                  |
| default_options     | list[str]                                                                                                                                                                                             | no       | Submit commands used by default, e.g., 'request_memory=4GB'.                                                                                                                                                      |
| default_setup       | list[str]                                                                                                                                                                                             | no       | Commands run at the start of every job.                                                                                                                                                                           |
| max_concurrent_jobs | int                                                                                                                                                                                                   | no       | How many of this project's jobs may sit in the queue (running or pending) at once. Null means no limit.                                                                                                           |
| osdf_dir            | str                                                                                                                                                                                                   | no       | Directory on the access point served by the Open Science Data Federation, e.g., '/ospool/ap40/data/$USER'. Images are put there, so machines running jobs get cached copies, rather than each job being sent one. |
| requirements        | list[str \| SystemNumberRequirement \| SystemValueRequirement \| SetupRequirement \| FontRequirement \| AwsCredentialsRequirement \| MatlabRequirement \| Requirement \| dict[str, RequirementAttrs]] | no       | What must be true of the access point before stages run, e.g., apps on PATH. Not checked on the machines jobs run on, which are chosen with 'default_options'.                                                    |
| description         | str                                                                                                                                                                                                   | no       | A description of the environment.                                                                                                                                                                                 |

#### `julia`

Model class: `JuliaEnvironment`

| Parameter   | Type                     | Required | Description                                                                                                                                                                             |
| ----------- | ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['julia']         | yes      | What kind of environment this is.                                                                                                                                                       |
| inputs      | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it. |
| with        | list[str]                | no       | Names of TeX Live environments whose programs this one's commands also get, e.g., for Matplotlib's usetex. They come after this environment's own on PATH and before the system's.      |
| path        | str                      | yes      | Path to the Julia project's Project.toml.                                                                                                                                               |
| julia       | str                      | yes      | Julia version to use.                                                                                                                                                                   |
| description | str                      | no       | A description of the environment.                                                                                                                                                       |

#### `matlab`

Model class: `MatlabEnvironment`

| Parameter   | Type                           | Required | Description                                                                                                                                                                                                                                                                    |
| ----------- | ------------------------------ | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| kind        | Literal['matlab']              | yes      | What kind of environment this is.                                                                                                                                                                                                                                              |
| inputs      | list[str \| EnvVarInput]       | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it.                                                                                        |
| release     | str \| list[str]               | no       | MATLAB release to run with, e.g., 'R2025b', or those allowed, e.g., '>=R2024b,<R2026a' or a list of either, which is locked to one: the one locked before while it's allowed, else the newest installed, else the newest. Defaults to the one on the PATH, which isn't locked. |
| products    | list[str]                      | no       | MATLAB products, e.g., toolboxes, needed, as MathWorks names them, e.g., 'Optimization Toolbox'.                                                                                                                                                                               |
| add_path    | str \| list[str \| MatlabPath] | no       | The project's own directories to put on MATLAB's path, e.g., its code or a Git submodule, each with its subdirectories unless it says 'recursive: false'.                                                                                                                      |
| packages    | list[str]                      | no       | Packages to install, e.g., 'chebfun', 'cvx@2.2.2', 'owner/repo' for a GitHub repository's, or one pinned to a commit with '@' and its full hash. Calkit locks them, so stages rerun only when what's installed changes.                                                        |
| channels    | list[str]                      | no       | mip channels to find packages in after mip-org/core, e.g., 'mip-org/labs'.                                                                                                                                                                                                     |
| description | str                            | no       | A description of the environment.                                                                                                                                                                                                                                              |

#### `matlab-docker`

Model class: `MatlabDockerEnvironment`

| Parameter   | Type                     | Required | Description                                                                                                                                                                             |
| ----------- | ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['matlab-docker'] | yes      | What kind of environment this is.                                                                                                                                                       |
| inputs      | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it. |
| version     | str                      | no       | MATLAB version to use.                                                                                                                                                                  |
| products    | list[str]                | no       | MATLAB products (toolboxes) required.                                                                                                                                                   |
| description | str                      | no       | A description of the environment.                                                                                                                                                       |

#### `nix`

Model class: `NixEnvironment`

| Parameter   | Type                     | Required | Description                                                                                                                                                                             |
| ----------- | ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['nix']           | yes      | What kind of environment this is.                                                                                                                                                       |
| inputs      | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it. |
| path        | str                      | yes      | Path to the project's flake.nix. The flake.lock alongside it is the reproducibility-anchoring lock file tracked as a DVC dependency.                                                    |
| shell       | str                      | no       | Name of the dev shell to enter, passed as #<shell> to 'nix develop'. Defaults to the flake's default dev shell.                                                                         |
| description | str                      | no       | A description of the environment.                                                                                                                                                       |

#### `npm`

Model class: `NpmEnvironment`

| Parameter   | Type                     | Required | Description                                                                                                                                                                             |
| ----------- | ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['npm']           | yes      | What kind of environment this is.                                                                                                                                                       |
| inputs      | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it. |
| with        | list[str]                | no       | Names of TeX Live environments whose programs this one's commands also get, e.g., for Matplotlib's usetex. They come after this environment's own on PATH and before the system's.      |
| path        | str                      | yes      | Path to the package.json. Packages are installed in node_modules beside it, and locked in package-lock.json.                                                                            |
| description | str                      | no       | A description of the environment.                                                                                                                                                       |

#### `octave`

Model class: `OctaveEnvironment`

| Parameter   | Type                           | Required | Description                                                                                                                                                                             |
| ----------- | ------------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['octave']              | yes      | What kind of environment this is.                                                                                                                                                       |
| inputs      | list[str \| EnvVarInput]       | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it. |
| octave      | str                            | no       | Octave version to run with, e.g., '10.3.0'. Defaults to the one on the PATH, which isn't locked.                                                                                        |
| add_path    | str \| list[str \| MatlabPath] | no       | The project's own directories to put on Octave's path, each with its subdirectories unless it says 'recursive: false'.                                                                  |
| packages    | list[str]                      | no       | Packages from Octave's package index, e.g., 'signal' or 'signal@1.4.9'. Calkit locks them, so stages rerun only when what's installed changes.                                          |
| description | str                            | no       | A description of the environment.                                                                                                                                                       |

#### `pbs`

Model class: `PBSEnvironment`

| Parameter           | Type                                                                                                                                                                                                  | Required | Description                                                                                                                                                                                                                                                  |
| ------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| kind                | Literal['pbs']                                                                                                                                                                                        | yes      | What kind of environment this is.                                                                                                                                                                                                                            |
| inputs              | list[str \| EnvVarInput]                                                                                                                                                                              | no       | Files in the project that 'default_setup' reads, e.g., a setup script it sources. Added as an input to every stage using this environment, so editing one reruns them. Must be inside the project: a stage can't depend on something the repo doesn't carry. |
| host                | str                                                                                                                                                                                                   | no       | Host on which to submit jobs, over SSH if not localhost.                                                                                                                                                                                                     |
| default_options     | list[str]                                                                                                                                                                                             | no       | Options passed to qsub by default.                                                                                                                                                                                                                           |
| default_setup       | list[str]                                                                                                                                                                                             | no       | Commands run at the start of every job script.                                                                                                                                                                                                               |
| max_concurrent_jobs | int                                                                                                                                                                                                   | no       | How many of this project's jobs may sit in the queue (running or pending) at once. Null means no limit.                                                                                                                                                      |
| requirements        | list[str \| SystemNumberRequirement \| SystemValueRequirement \| SetupRequirement \| FontRequirement \| AwsCredentialsRequirement \| MatlabRequirement \| Requirement \| dict[str, RequirementAttrs]] | no       | What must be true of this machine before stages run on it: apps on PATH, environmental variables, setup steps, and constraints on properties like CPU count. Checked on the machine this environment names, which is not necessarily this one.               |
| description         | str                                                                                                                                                                                                   | no       | A description of the environment.                                                                                                                                                                                                                            |

#### `pixi`

Model class: `PixiEnvironment`

| Parameter   | Type                     | Required | Description                                                                                                                                                                             |
| ----------- | ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['pixi']          | yes      | What kind of environment this is.                                                                                                                                                       |
| inputs      | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it. |
| with        | list[str]                | no       | Names of TeX Live environments whose programs this one's commands also get, e.g., for Matplotlib's usetex. They come after this environment's own on PATH and before the system's.      |
| path        | str                      | yes      | Path to the Pixi manifest file.                                                                                                                                                         |
| name        | str                      | no       | Name of the environment within the Pixi manifest.                                                                                                                                       |
| description | str                      | no       | A description of the environment.                                                                                                                                                       |

#### `renv`

Model class: `REnvironment`

| Parameter   | Type                     | Required | Description                                                                                                                                                                             |
| ----------- | ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['renv']          | yes      | What kind of environment this is.                                                                                                                                                       |
| inputs      | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it. |
| with        | list[str]                | no       | Names of TeX Live environments whose programs this one's commands also get, e.g., for Matplotlib's usetex. They come after this environment's own on PATH and before the system's.      |
| path        | str                      | yes      | Path to the project's DESCRIPTION file. The renv lock file is created next to it.                                                                                                       |
| r           | str                      | no       | R version to use, e.g., '4.5'. Defaults to the one in the renv lock file.                                                                                                               |
| prefix      | str                      | no       | Path at which to create the environment.                                                                                                                                                |
| description | str                      | no       | A description of the environment.                                                                                                                                                       |

#### `slurm`

Model class: `SlurmEnvironment`

| Parameter           | Type                                                                                                                                                                                                  | Required | Description                                                                                                                                                                                                                                                     |
| ------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind                | Literal['slurm']                                                                                                                                                                                      | yes      | What kind of environment this is.                                                                                                                                                                                                                               |
| inputs              | list[str \| EnvVarInput]                                                                                                                                                                              | no       | Files in the project that 'default_setup' reads, e.g., a setup script it sources. Added as an input to every stage using this environment, so editing one reruns them. Must be inside the project: a stage can't depend on something the repo doesn't carry.    |
| host                | str                                                                                                                                                                                                   | no       | Host on which to submit jobs, over SSH if not localhost.                                                                                                                                                                                                        |
| default_options     | list[str]                                                                                                                                                                                             | no       | Options passed to sbatch by default.                                                                                                                                                                                                                            |
| default_setup       | list[str]                                                                                                                                                                                             | no       | Commands run at the start of every job script.                                                                                                                                                                                                                  |
| max_concurrent_jobs | int                                                                                                                                                                                                   | no       | How many of this project's jobs may sit in the queue (running or pending) at once. Submissions beyond the limit wait for a slot, so an iterated stage does not flood a shared cluster's queue with every one of its jobs at the same time. Null means no limit. |
| requirements        | list[str \| SystemNumberRequirement \| SystemValueRequirement \| SetupRequirement \| FontRequirement \| AwsCredentialsRequirement \| MatlabRequirement \| Requirement \| dict[str, RequirementAttrs]] | no       | What must be true of this machine before stages run on it: apps on PATH, environmental variables, setup steps, and constraints on properties like CPU count. Checked on the machine this environment names, which is not necessarily this one.                  |
| description         | str                                                                                                                                                                                                   | no       | A description of the environment.                                                                                                                                                                                                                               |

#### `switch`

Model class: `SwitchEnvironment`

One of several environments, picked by the machine Calkit runs on.

`switch` lists the options in order, and the first whose `when`
conditions this machine all meets is picked. The last option can leave
out `when` to be the default. Each condition is one `name: value`
pair:

- `app_exists`: an app on `PATH`.
- `env_var_set`: an environmental variable that is set.
- `env_var_equals`: `NAME=value` for an environmental variable.
- `hostname_matches`: a glob the hostname matches, ignoring case.
- `os_is`: `linux`, `macos` or `windows`.
- `machine_id_equals`: this machine's ID, as
  `calkit describe system` shows it.
- `gpu_vendor_is`: `amd`, `nvidia` or `apple`, for one of the
  machine's GPUs.
- `gpu_arch_is`: one of the machine's GPUs' architecture, e.g.,
  `gfx1201` or `sm_89`.
- `gpu_name_matches`: a glob one of the machine's GPUs' names
  matches, ignoring case.

A list of values means any one of them. To pick an environment when
either of two conditions holds, list it as two options. For example:

```yaml
cluster:
  kind: switch
  switch:
    - when:
        - os_is: linux
        - app_exists: sbatch
      use: any-slurm
    - when:
        - env_var_equals: NERSC_HOST=perlmutter
      use: perlmutter
    - when:
        - hostname_matches: ["*.gps.caltech.edu", "*.hpc.caltech.edu"]
      use: clima
    - use: clima-remote
```

The conditions are checked on the machine Calkit runs on, which is
where the pick is made, even when the option picked is another
machine.

An environment only the switch uses can be defined in place instead of
named, e.g., `use: {kind: slurm}`. It's named after the switch and
its position, e.g., `cluster.1` for the first option, which is what
`calkit xenv -n` and messages call it.

The options are either all machines (`system`, `slurm` or
`pbs`), so the switch can be the outer half of a composite
environment like `cluster:py`, or all runtimes, e.g., one per
operating system. An option can't be another switch, or `_system`;
to pick this machine as it is, define an environment with
`kind: system` and use that.

Stages depend on the switch's definition and its options', so editing
them reruns those stages, but not on which option was picked, so
moving between machines the switch covers doesn't. A stage whose
switch picks nothing on this machine can't run here, and is skipped.

An option's `lock` is part of the switch's too, so relocking the
option, with `relock: auto` or `calkit update env --lock`, reruns
the switch's stages. The first time a switch is checked, its options
with a `host` are locked from there. An option without one is locked
the first time it's checked on its own machine, which reruns nothing,
since only a machine taking up its option has changed.

| Parameter   | Type                                                                                                                                                                                                                                                                                                                                                                         | Required | Description                                                                                                                                                                                                                                                                                                                                                                                                                  |
| ----------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['switch']                                                                                                                                                                                                                                                                                                                                                            | yes      | What kind of environment this is.                                                                                                                                                                                                                                                                                                                                                                                            |
| inputs      | list[str \| EnvVarInput]                                                                                                                                                                                                                                                                                                                                                     | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it.                                                                                                                                                                                                                                      |
| switch      | list[SwitchOption]                                                                                                                                                                                                                                                                                                                                                           | yes      | Environments to pick from, tried in order.                                                                                                                                                                                                                                                                                                                                                                                   |
| lock        | list[Literal['os'\|'os-version'\|'platform'\|'machine'\|'processor'\|'hostname'\|'machine-id'\|'cpu-count'\|'memory-gb'\|'python-version'\|'calkit-python-version'\|'python-implementation'\|'git-version'\|'docker-version'\|'conda-version'\|'mamba-version'\|'uv-version'\|'pixi-version'\|'julia-version'\|'juliaup-version'\|'rscript-version'\|'brew-version'] \| str] | no       | Properties of the machine the picked environment runs on that results depend on, recorded the first time the switch is checked, as for a 'system' environment.                                                                                                                                                                                                                                                               |
| relock      | Literal['manual'\|'auto']                                                                                                                                                                                                                                                                                                                                                    | no       | What happens on a machine whose locked properties differ from the lock. 'manual' keeps the lock, and a stage that needs to run there is skipped by 'calkit run', and refused by 'calkit xenv', until 'calkit update env --lock' is run. 'auto' rewrites the lock, rerunning the stages that depend on it, for results that should follow the machine, e.g., ones that depend on the version of a tool Calkit doesn't manage. |
| description | str                                                                                                                                                                                                                                                                                                                                                                          | no       | A description of the environment.                                                                                                                                                                                                                                                                                                                                                                                            |

#### `system`

Model class: `SystemEnvironment`

The machine as it is, with nothing built, installed, or isolated.

An escape hatch for software Calkit doesn't manage, e.g., a site-wide
module system or a hand-built toolchain. Nothing is pinned by default,
since opting out of isolation is the whole point of this kind, so
`lock` is how a project says which properties of the machine its
results actually depend on.

Locked properties are recorded in the environment's lock file, which
stages depend on, the first time the environment is checked. A
property added to `lock` later is recorded from the first machine
matching the rest. After that, the lock is not rewritten when the
project moves to a machine where they differ, so stages that are up
to date stay up to date.
Checking the environment there warns about the difference, and a stage
that needs to run is skipped by `calkit run`, since its result would
not be comparable with the existing ones. To make the new machine the
one results come from, run `calkit update env -n NAME --lock`, which
updates the lock and invalidates the stages that depend on it. With
`relock: auto`, that happens on its own, for results that should
follow the machine.

`requirements` is the other half, and answers a different question.
It says what must be _true_ of this machine---apps that must be
installed, variables that must be set, at least this many CPUs---and
is checked before anything runs, on the machine the environment names.
A stage whose requirements aren't met there is skipped, keeping its
outputs, while a locked property records what results were computed
with. One gates, the other pins, so a property that matters both ways
is written in both places.

`default_setup` is what has to be _done_ on this machine before a
stage can run: sourcing a site setup script, loading modules, putting a
hand-built toolchain on the `PATH`. It runs in the same shell as the
stage's own command, so a variable it sets or a function it defines is
in scope for the stage, whether or not it was exported---only a child
process needs that. This is why it can't be a `setup` requirement:
those run in a shell of their own and are cached, since they check
whether something has been done rather than doing it every time.

It is not recorded in the environment's lock file. The pipeline
compiler merges it with each stage's own `setup` and writes the
result beside the pipeline, which the stage depends on---so changing
it reruns exactly the stages that run it, and not the ones whose
`env_default_setup` means they never do.

`host` names the machine. SSH is how a machine is reached, not a kind
of environment, so there is no separate `ssh` kind: a system env whose
host isn't this machine is reached over SSH, and one whose host is this
machine runs here, the same way a SLURM env does. The built-in
`_system` environment is shorthand for this kind on `localhost`
with nothing locked.

`machine_id` says _which_ machine, where `host` only says what it
answers to. Names are renamed, resolve differently from different
networks, and are reused; a project that means one particular machine
can name it here instead and have that survive all of it. It replaces
the name in deciding whether this is that machine, and is checked again
on the far end when it isn't---so a host that has come to point at a
different box is reported rather than run on. `host` is still what
reaches it, so both are worth declaring for a machine that isn't this
one. Run `calkit describe system` on a machine to read its ID.

Declaring one says where to run, which is a separate question from
whether results depend on the machine: moving a project to a new one
and updating this need not invalidate everything computed on the old
one. Whether it does is left to `lock`, where `machine-id` is
available for projects whose results really are machine-specific.

`wdir` is the project's workspace on that host---the directory the
stage runs in. It defaults to
`~/.calkit/workspaces/<hub>/<owner>/<name>`, so a project that just
names a host lands somewhere predictable rather than having to spell
out a path that is the same on every machine anyway. Qualified by hub
and owner because a host is shared, and hidden because transfers check
out with `--force`: a path that looks like the user's own checkout is
one whose edits would be silently destroyed.

What moves in and out of that workspace is deliberately not declared
here. An environment doesn't know which files a stage reads, so a list
kept alongside it can fall behind the pipeline and quietly run against
stale inputs; the paths are taken from the stage instead.

| Parameter     | Type                                                                                                                                                                                                                                                                                                                                                                         | Required | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| ------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind          | Literal['system']                                                                                                                                                                                                                                                                                                                                                            | yes      | What kind of environment this is.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| inputs        | list[str \| EnvVarInput]                                                                                                                                                                                                                                                                                                                                                     | no       | Files in the project that 'default_setup' reads, e.g., a setup script it sources. Added as an input to every stage using this environment, so editing one reruns them. Must be inside the project: a stage can't depend on something the repo doesn't carry.                                                                                                                                                                                                                                                                                      |
| host          | str                                                                                                                                                                                                                                                                                                                                                                          | no       | Host on which to run. Reached over SSH unless it names this machine.                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| machine_id    | str                                                                                                                                                                                                                                                                                                                                                                          | no       | Stable identifier of the machine to run on, as reported by 'calkit describe system'. Decides whether this is that machine, in place of matching 'host' by name; 'host' is still how the machine is reached when it isn't this one. Says where to run, not that results depend on the machine; lock 'machine-id' for that.                                                                                                                                                                                                                         |
| user          | str                                                                                                                                                                                                                                                                                                                                                                          | no       | User to connect as. Left to SSH by default, which resolves it from ~/.ssh/config or falls back to the current user.                                                                                                                                                                                                                                                                                                                                                                                                                               |
| ssh_key       | str                                                                                                                                                                                                                                                                                                                                                                          | no       | Path to the SSH private key used to reach another host. Left to SSH and its agent by default.                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| wdir          | str                                                                                                                                                                                                                                                                                                                                                                          | no       | The project's workspace on the host, in which stages run. A relative path is taken from the connecting user's home directory. Defaults to '.calkit/workspaces/<hub>/<owner>/<name>'.                                                                                                                                                                                                                                                                                                                                                              |
| default_setup | list[str]                                                                                                                                                                                                                                                                                                                                                                    | no       | Commands run in the same shell, before every stage that uses this environment, e.g., 'module load cuda' or a site setup script that exports compiler paths. Merged with each stage's own 'setup' when the pipeline is compiled and written beside it, which the stage depends on, so changing them reruns the stages that actually run them.                                                                                                                                                                                                      |
| shell         | Literal['sh'\|'bash'\|'zsh']                                                                                                                                                                                                                                                                                                                                                 | no       | Shell in which setup commands run, both 'default_setup' and a stage's own 'setup', together with the stage's command. Defaults to bash, since 'source' is a bashism and sourcing a setup script is the usual reason to have setup commands. Ignored when neither this environment nor any stage using it has setup commands. Setting it to anything but 'bash' is recorded in the environment's lock file, since unlike the commands themselves the shell isn't in the compiled command, so stages that run setup commands rerun when it changes. |
| lock          | list[Literal['os'\|'os-version'\|'platform'\|'machine'\|'processor'\|'hostname'\|'machine-id'\|'cpu-count'\|'memory-gb'\|'python-version'\|'calkit-python-version'\|'python-implementation'\|'git-version'\|'docker-version'\|'conda-version'\|'mamba-version'\|'uv-version'\|'pixi-version'\|'julia-version'\|'juliaup-version'\|'rscript-version'\|'brew-version'] \| str] | no       | Properties of the machine this environment's results depend on, recorded the first time it is checked. Besides those listed, any app's version can be locked as '<app>-version', and any version is locked up to its patch part, or to another precision with '-major', '-minor', or '-full', e.g., 'python-version-minor'. 'relock' says what happens on a machine where they differ. Empty means nothing about the machine is pinned.                                                                                                           |
| relock        | Literal['manual'\|'auto']                                                                                                                                                                                                                                                                                                                                                    | no       | What happens on a machine whose locked properties differ from the lock. 'manual' keeps the lock, and a stage that needs to run there is skipped by 'calkit run', and refused by 'calkit xenv', until 'calkit update env --lock' is run. 'auto' rewrites the lock, rerunning the stages that depend on it, for results that should follow the machine, e.g., ones that depend on the version of a tool Calkit doesn't manage.                                                                                                                      |
| requirements  | list[str \| SystemNumberRequirement \| SystemValueRequirement \| SetupRequirement \| FontRequirement \| AwsCredentialsRequirement \| MatlabRequirement \| Requirement \| dict[str, RequirementAttrs]]                                                                                                                                                                        | no       | What must be true of this machine before stages run on it: apps on PATH, environmental variables, setup steps, and constraints on properties like CPU count. Checked on the machine this environment names, which is not necessarily this one.                                                                                                                                                                                                                                                                                                    |
| description   | str                                                                                                                                                                                                                                                                                                                                                                          | no       | A description of the environment.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |

#### `texlive`

Model class: `TexLiveEnvironment`

| Parameter      | Type                     | Required | Description                                                                                                                                                                                                                  |
| -------------- | ------------------------ | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind           | Literal['texlive']       | yes      | What kind of environment this is.                                                                                                                                                                                            |
| inputs         | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it.                                      |
| release        | int                      | no       | TeX Live release, e.g., 2025, to install packages from. A past release's repository is frozen, so its lock pins every package for good. Defaults to the latest frozen release.                                               |
| packages       | list[str]                | no       | TeX Live packages to install, beyond the base set every TeX Live environment has (pdfLaTeX, LuaLaTeX, and latexmk). What they depend on comes with them, and packages a build finds missing are added to the lock, not here. |
| platforms      | list[str]                | no       | TeX Live platforms to lock for. Defaults to macOS, Windows, and Linux on x86_64 and ARM.                                                                                                                                     |
| repository_url | str                      | no       | TeX Live repository URL to install from instead of the one for 'release', e.g., a local mirror.                                                                                                                              |
| pandoc         | str \| bool              | no       | Pandoc to include, for Markdown built into PDFs: a version, e.g., '3.12', or true for Calkit's default. Downloaded from pandoc's releases and pinned in the lock.                                                            |
| description    | str                      | no       | A description of the environment.                                                                                                                                                                                            |

#### `uv`

Model class: `UvEnvironment`

| Parameter   | Type                     | Required | Description                                                                                                                                                                                          |
| ----------- | ------------------------ | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['uv']            | yes      | What kind of environment this is.                                                                                                                                                                    |
| inputs      | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it.              |
| with        | list[str]                | no       | Names of TeX Live environments whose programs this one's commands also get, e.g., for Matplotlib's usetex. They come after this environment's own on PATH and before the system's.                   |
| path        | str                      | yes      | Path to the uv project's pyproject.toml.                                                                                                                                                             |
| extras      | list[str \| UvExtra]     | no       | Extras of the project to install, each named or given with the machines it's for. They're passed to both 'uv sync' and 'uv run', so they're installed even when the environment isn't checked first. |
| description | str                      | no       | A description of the environment.                                                                                                                                                                    |

#### `uv-venv`

Model class: `UvVenvEnvironment`

| Parameter   | Type                     | Required | Description                                                                                                                                                                             |
| ----------- | ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['uv-venv']       | yes      | What kind of environment this is.                                                                                                                                                       |
| inputs      | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it. |
| with        | list[str]                | no       | Names of TeX Live environments whose programs this one's commands also get, e.g., for Matplotlib's usetex. They come after this environment's own on PATH and before the system's.      |
| path        | str                      | yes      | Path to the requirements file, e.g., requirements.txt.                                                                                                                                  |
| prefix      | str                      | no       | Path at which to create the environment. If unset, this is resolved on the fly, defaulting to .venv next to the spec file, nesting under .calkit/envs/{name}/.venv on conflict.         |
| python      | str                      | no       | Python version to use when creating the environment.                                                                                                                                    |
| description | str                      | no       | A description of the environment.                                                                                                                                                       |

#### `venv`

Model class: `VenvEnvironment`

| Parameter   | Type                     | Required | Description                                                                                                                                                                             |
| ----------- | ------------------------ | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kind        | Literal['venv']          | yes      | What kind of environment this is.                                                                                                                                                       |
| inputs      | list[str \| EnvVarInput] | no       | Files in the project this environment is built from that its spec doesn't name, e.g., a local package it installs. Editing one rebuilds the environment and reruns the stages using it. |
| with        | list[str]                | no       | Names of TeX Live environments whose programs this one's commands also get, e.g., for Matplotlib's usetex. They come after this environment's own on PATH and before the system's.      |
| path        | str                      | yes      | Path to the requirements file, e.g., requirements.txt.                                                                                                                                  |
| prefix      | str                      | no       | Path at which to create the environment. If unset, this is resolved on the fly, defaulting to .venv next to the spec file, nesting under .calkit/envs/{name}/.venv on conflict.         |
| python      | str                      | no       | Python version to use when creating the environment.                                                                                                                                    |
| description | str                      | no       | A description of the environment.                                                                                                                                                       |

<!-- AUTO-GENERATED: ENV-KINDS:END -->

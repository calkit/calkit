"""Models for the environments a project's stages run in, as
``calkit.yaml``'s ``environments`` section defines them.
"""

from __future__ import annotations

from typing import Literal

from pydantic import (
    AliasChoices,
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    field_validator,
    model_validator,
)
from typing_extensions import Annotated

from calkit.models.base import Model
from calkit.models.io import EnvVarInput
from calkit.models.pipeline import RelativeChildPathString
from calkit.models.requirements import (
    RequirementType,
)

# The kinds that describe a machine, so can have 'requirements'
ENV_KINDS_WITH_REQUIREMENTS = ("htcondor", "pbs", "slurm", "system")


def get_requirements_problem(env: dict) -> str | None:
    """Why an environment can't have its 'requirements', if it can't."""
    kind = env.get("kind")
    if "requirements" not in env or kind in ENV_KINDS_WITH_REQUIREMENTS:
        return None
    if kind == "switch":
        where = "on the machine environments it picks from"
    else:
        where = "on a machine or scheduler environment it runs inside"
    return (
        f"A '{kind}' environment can't have 'requirements', since they "
        f"describe a machine; put them on the stages using it, or {where}"
    )


class Environment(Model):
    """Base class for environments, which is never used directly.

    Environments are always one of the ``kind``-specific subclasses below;
    this only holds the fields they all share.
    """

    # Extra keys are allowed for the same reason as on ProjectInfo: the set
    # of per-kind options is still growing. ``kind`` is still closed, so an
    # unknown kind is reported rather than silently accepted.
    model_config = ConfigDict(populate_by_name=True)
    kind: Literal[
        "apptainer",
        "conda",
        "docker",
        "htcondor",
        "julia",
        "matlab",
        "matlab-docker",
        "nix",
        "octave",
        "pbs",
        "slurm",
        "system",
        "uv",
        "pixi",
        "venv",
        "uv-venv",
        "renv",
        "switch",
        "texlive",
        "npm",
        "bun",
    ] = Field(description="What kind of environment this is.")
    # Note: ``path`` is declared on the specific subclasses that need it (most
    # of them, required; optional for Docker) rather than here, so subclasses
    # without a spec file (e.g. MATLAB in Docker/Slurm/PBS) don't carry an unused field
    # and a required ``path`` doesn't conflict with the base's optional one.
    description: str | None = Field(
        default=None, description="A description of the environment."
    )
    inputs: list[RelativeChildPathString | EnvVarInput] | None = Field(
        default=None,
        validation_alias=AliasChoices("inputs", "deps"),
        description="Files in the project this environment is built from "
        "that its spec doesn't name, e.g., a local package it installs. "
        "Editing one rebuilds the environment and reruns the stages using "
        "it.",
    )

    @model_validator(mode="before")
    @classmethod
    def _refuse_requirements(cls, data: object) -> object:
        # Requirements describe a machine, so only machine kinds take them
        if isinstance(data, dict):
            problem = get_requirements_problem(data)
            if problem is not None:
                raise ValueError(problem)
        return data


class ComposableEnvironment(Environment):
    """Base class for the kinds other environments can be composed into."""

    with_: list[str] = Field(
        default=[],
        alias="with",
        description=(
            "Names of TeX Live environments whose programs this one's "
            "commands also get, e.g., for Matplotlib's usetex. They come "
            "after this environment's own on PATH and before the system's."
        ),
    )


class CondaEnvironment(ComposableEnvironment):
    kind: Literal["conda"] = "conda"
    path: str = Field(description="Path to the Conda environment YAML file.")
    prefix: str | None = Field(
        default=None, description="Path at which to create the environment."
    )


class VenvEnvironment(ComposableEnvironment):
    kind: Literal["venv"] = "venv"
    path: str = Field(
        description="Path to the requirements file, e.g., requirements.txt."
    )
    prefix: str | None = Field(
        default=None,
        description=(
            "Path at which to create the environment. If unset, this is "
            "resolved on the fly, defaulting to .venv next to the spec file, "
            "nesting under .calkit/envs/{name}/.venv on conflict."
        ),
    )
    python: str | None = Field(
        default=None,
        description="Python version to use when creating the environment.",
    )


_OsName = Literal["linux", "macos", "windows"]
_EnvVarSetting = Annotated[str, Field(pattern=r"^[^=]+=")]
_GpuVendor = Literal["amd", "nvidia", "apple"]


class AppExistsCondition(Model):
    model_config = ConfigDict(extra="forbid")
    app_exists: str | list[str] = Field(
        description="App that must be on PATH, e.g., 'sbatch'."
    )


class EnvVarSetCondition(Model):
    model_config = ConfigDict(extra="forbid")
    env_var_set: str | list[str] = Field(
        description="Environmental variable that must be set."
    )


class EnvVarExistsCondition(Model):
    """The old name for ``env_var_set``, still honored."""

    model_config = ConfigDict(extra="forbid")
    env_var_exists: str | list[str] = Field(
        description="Deprecated alias for 'env_var_set'.",
        json_schema_extra={"deprecated": True},
    )


class EnvVarEqualsCondition(Model):
    model_config = ConfigDict(extra="forbid")
    env_var_equals: _EnvVarSetting | list[_EnvVarSetting] = Field(
        description="'NAME=value' an environmental variable must be set to, "
        "e.g., 'NERSC_HOST=perlmutter'."
    )


class HostnameMatchesCondition(Model):
    model_config = ConfigDict(extra="forbid")
    hostname_matches: str | list[str] = Field(
        description="Glob the hostname must match, case-insensitively, "
        "e.g., '*.cluster.edu'."
    )


class OsIsCondition(Model):
    model_config = ConfigDict(extra="forbid")
    os_is: _OsName | list[_OsName] = Field(
        description="Operating system: 'linux', 'macos' or 'windows'."
    )


class MachineIdEqualsCondition(Model):
    model_config = ConfigDict(extra="forbid")
    machine_id_equals: str | list[str] = Field(
        description="ID of the machine, as 'calkit describe system' shows "
        "it, ignoring case and dashes."
    )


class GpuVendorIsCondition(Model):
    model_config = ConfigDict(extra="forbid")
    gpu_vendor_is: _GpuVendor | list[_GpuVendor] = Field(
        description="Vendor of one of the machine's GPUs: 'amd', 'nvidia' "
        "or 'apple'."
    )


class GpuArchIsCondition(Model):
    model_config = ConfigDict(extra="forbid")
    gpu_arch_is: str | list[str] = Field(
        description="Architecture of one of the machine's GPUs, ignoring "
        "case, e.g., 'gfx1201' for an AMD Radeon RX 9070 or 'sm_89' for an "
        "NVIDIA RTX 4090."
    )


class GpuNameMatchesCondition(Model):
    model_config = ConfigDict(extra="forbid")
    gpu_name_matches: str | list[str] = Field(
        description="Glob the name of one of the machine's GPUs must match, "
        "case-insensitively, e.g., '*RTX 40*'."
    )


_SWITCH_CONDITIONS: list[type[Model]] = [
    AppExistsCondition,
    EnvVarSetCondition,
    EnvVarEqualsCondition,
    HostnameMatchesCondition,
    OsIsCondition,
    MachineIdEqualsCondition,
    GpuVendorIsCondition,
    GpuArchIsCondition,
    GpuNameMatchesCondition,
]


def _switch_condition_name(value: object) -> str | None:
    # A condition is a one-key map, and the key says which it is
    if isinstance(value, Model):
        return next(iter(type(value).model_fields))
    if isinstance(value, dict) and len(value) == 1:
        return str(next(iter(value)))
    return None


SwitchCondition = Annotated[
    Annotated[AppExistsCondition, Tag("app_exists")]
    | Annotated[EnvVarSetCondition, Tag("env_var_set")]
    | Annotated[EnvVarExistsCondition, Tag("env_var_exists")]
    | Annotated[EnvVarEqualsCondition, Tag("env_var_equals")]
    | Annotated[HostnameMatchesCondition, Tag("hostname_matches")]
    | Annotated[OsIsCondition, Tag("os_is")]
    | Annotated[MachineIdEqualsCondition, Tag("machine_id_equals")]
    | Annotated[GpuVendorIsCondition, Tag("gpu_vendor_is")]
    | Annotated[GpuArchIsCondition, Tag("gpu_arch_is")]
    | Annotated[GpuNameMatchesCondition, Tag("gpu_name_matches")],
    Discriminator(
        _switch_condition_name,
        custom_error_type="switch_condition",
        custom_error_message="A condition is one 'name: value' pair, "
        "e.g., 'os_is: linux', named one of: "
        + ", ".join(next(iter(c.model_fields)) for c in _SWITCH_CONDITIONS)
        + "; list several to require all of them",
    ),
]


class UvExtra(Model):
    """An extra of a uv project, installed only on the machines it's for.

    For a dependency built for particular hardware, e.g., a PyTorch for one
    GPU architecture. ``when`` takes the conditions a switch environment's
    options do, and the extra is installed where all of them hold. One that
    doesn't hold here is left out rather than reported, since it describes a
    different machine, not a problem with this one.
    """

    model_config = ConfigDict(extra="forbid")
    name: str = Field(description="Name of the extra in pyproject.toml.")
    when: Annotated[list[SwitchCondition], Field(min_length=1)] = Field(
        description="Conditions this machine must all meet for the extra to "
        "be installed, e.g., 'gpu_arch_is: gfx1201'. To always install it, "
        "list it by name instead."
    )


class UvEnvironment(ComposableEnvironment):
    kind: Literal["uv"] = "uv"
    path: str = Field(description="Path to the uv project's pyproject.toml.")
    extras: list[str | UvExtra] = Field(
        default=[],
        description="Extras of the project to install, each named or given "
        "with the machines it's for. They're passed to both 'uv sync' and "
        "'uv run', so they're installed even when the environment isn't "
        "checked first.",
    )


class UvVenvEnvironment(ComposableEnvironment):
    kind: Literal["uv-venv"] = "uv-venv"
    path: str = Field(
        description="Path to the requirements file, e.g., requirements.txt."
    )
    prefix: str | None = Field(
        default=None,
        description=(
            "Path at which to create the environment. If unset, this is "
            "resolved on the fly, defaulting to .venv next to the spec file, "
            "nesting under .calkit/envs/{name}/.venv on conflict."
        ),
    )
    python: str | None = Field(
        default=None,
        description="Python version to use when creating the environment.",
    )


class PixiEnvironment(ComposableEnvironment):
    kind: Literal["pixi"] = "pixi"
    path: str = Field(description="Path to the Pixi manifest file.")
    name: str | None = Field(
        default=None,
        description="Name of the environment within the Pixi manifest.",
    )


class NpmEnvironment(ComposableEnvironment):
    kind: Literal["npm"] = "npm"
    path: str = Field(
        description="Path to the package.json. Packages are installed in "
        "node_modules beside it, and locked in package-lock.json."
    )


class BunEnvironment(ComposableEnvironment):
    kind: Literal["bun"] = "bun"
    path: str = Field(
        description="Path to the package.json. Packages are installed in "
        "node_modules beside it, and locked in bun.lock. Commands run "
        "JavaScript with Bun, including those written for Node."
    )


class NixEnvironment(Environment):
    kind: Literal["nix"] = "nix"
    path: str = Field(
        description=(
            "Path to the project's flake.nix. The flake.lock alongside it is "
            "the reproducibility-anchoring lock file tracked as a DVC "
            "dependency."
        )
    )
    shell: str | None = Field(
        default=None,
        description=(
            "Name of the dev shell to enter, passed as #<shell> to "
            "'nix develop'. Defaults to the flake's default dev shell."
        ),
    )


class TexLiveEnvironment(Environment):
    kind: Literal["texlive"] = "texlive"
    release: int | None = Field(
        default=None,
        description=(
            "TeX Live release, e.g., 2025, to install packages from. A "
            "past release's repository is frozen, so its lock pins every "
            "package for good. Defaults to the latest frozen release."
        ),
    )
    packages: list[str] = Field(
        default=[],
        description=(
            "TeX Live packages to install, beyond the base set every "
            "TeX Live environment has (pdfLaTeX, LuaLaTeX, and latexmk). "
            "What they depend on comes with them, and packages a build "
            "finds missing are added to the lock, not here."
        ),
    )
    platforms: list[str] | None = Field(
        default=None,
        description=(
            "TeX Live platforms to lock for. Defaults to macOS, Windows, "
            "and Linux on x86_64 and ARM."
        ),
    )
    repository_url: str | None = Field(
        default=None,
        description=(
            "TeX Live repository URL to install from instead of the one "
            "for 'release', e.g., a local mirror."
        ),
    )
    pandoc: str | bool | None = Field(
        default=None,
        description=(
            "Pandoc to include, for Markdown built into PDFs: a version, "
            "e.g., '3.12', or true for Calkit's default. Downloaded from "
            "pandoc's releases and pinned in the lock."
        ),
    )


class DockerEnvironment(Environment):
    # A Docker environment has to say either what image to use or what to
    # build one from. With neither there is nothing to run in, so the schema
    # says so rather than leaving it to fail at run time
    model_config = ConfigDict(
        populate_by_name=True,
        json_schema_extra={
            # Both fields are nullable, and 'required' only asks that the
            # key is there, so each branch asks for a string as well:
            # 'image: null' says no more about what to run in than leaving
            # it out does
            "anyOf": [
                {
                    "required": ["image"],
                    "properties": {"image": {"type": "string"}},
                },
                {
                    "required": ["path"],
                    "properties": {"path": {"type": "string"}},
                },
            ]
        },
    )
    kind: Literal["docker"] = "docker"
    path: str | None = Field(
        default=None,
        description=(
            "Path to the Dockerfile. Optional, since Docker environments can "
            "be defined purely by an image."
        ),
    )
    image: str | None = Field(
        default=None,
        description=(
            "Name of the Docker image. Optional for an environment with a "
            "Dockerfile, which is named after the project and environment "
            "it belongs to, e.g., 'someone/some-project.my-env'. Required "
            "for one defined purely by an image."
        ),
    )
    registry: str | None = Field(
        default=None,
        description=(
            "Registry prefix images built from this environment's Dockerfile "
            "are pushed to and pulled from, e.g., "
            "'ghcr.io/someone/some-project', or 'ghcr.io' for the "
            "project's own namespace in the GitHub Container Registry. "
            "Images are kept local if this is unset or null."
        ),
    )
    build_platforms: list[str] | None = Field(
        default=None,
        description=(
            "Platforms to build the image for, e.g., "
            "['linux/amd64', 'linux/arm64'], as opposed to 'platform', which "
            "is the one it's pulled and run as. Building for more than one "
            "requires a registry, since a multi-platform image can only be "
            "kept in one."
        ),
    )
    layers: list[str] | None = Field(
        default=None,
        description="Predefined layers to add to the generated Dockerfile.",
    )
    shell: Literal["bash", "sh"] = Field(
        default="sh", description="Shell used to run commands in the image."
    )
    command_mode: Literal["shell", "entrypoint"] = Field(
        default="shell",
        description="Whether commands run through a shell or the image's "
        "entrypoint.",
    )
    platform: str | None = Field(
        default=None, description="Platform to run as, e.g., 'linux/amd64'."
    )
    wdir: str | None = Field(
        default=None,
        description="Working directory inside the container. Defaults to "
        "'/work'.",
    )
    user: str | None = Field(
        default=None,
        description="User to run the container as. Defaults to the host user.",
    )
    inputs: list[str | EnvVarInput] | None = Field(
        default=None,
        # See the note on the other environments that take this field
        validation_alias=AliasChoices("inputs", "deps"),
        description="Files added to the container as dependencies. Their "
        "checksums are recorded in the environment's lock file, so editing "
        "one rebuilds the image and reruns the stages that use it.",
    )
    env_vars: dict[str, str] | None = Field(
        default=None,
        description="Environmental variables to set in the container.",
    )
    ports: list[str] | None = Field(
        default=None, description="Ports to expose, e.g., '8080:80'."
    )
    gpus: str | None = Field(
        default=None,
        description="GPUs to make available, passed to 'docker run --gpus'.",
    )
    args: list[str] | None = Field(
        default=None, description="Extra arguments passed to 'docker run'."
    )
    jupyter_kernel: str | None = Field(
        default=None,
        description=(
            "Name of the Jupyter kernel inside the image, used when executing "
            "notebooks with 'calkit nb execute'. Defaults to 'python3', or "
            "'ir' for R images."
        ),
    )

    @model_validator(mode="after")
    def check_image_or_path(self) -> "DockerEnvironment":
        if not self.image and not self.path:
            raise ValueError(
                "A Docker environment must define 'image', naming an image "
                "to run in, or 'path', naming a Dockerfile to build one from"
            )
        return self


class ApptainerEnvironment(Environment):
    model_config = ConfigDict(
        populate_by_name=True,
        json_schema_extra={
            # As for Docker, null doesn't count as defining either
            "anyOf": [
                {
                    "required": ["image"],
                    "properties": {"image": {"type": "string"}},
                },
                {
                    "required": ["path"],
                    "properties": {"path": {"type": "string"}},
                },
            ]
        },
    )
    kind: Literal["apptainer"] = "apptainer"
    path: str | None = Field(
        default=None,
        description="Path to a definition file to build the image from.",
    )
    image: str | None = Field(
        default=None,
        description="Image to run in, e.g., 'docker://python:3.14', or the "
        "path of a '.sif' file in the project. One from a 'docker://' or "
        "'oras://' registry is locked to its digest.",
    )
    build_args: list[str] | None = Field(
        default=None,
        description="Extra arguments passed to 'apptainer build'.",
    )
    shell: Literal["bash", "sh"] = Field(
        default="sh", description="Shell used to run commands in the image."
    )
    wdir: str | None = Field(
        default=None,
        description="Where the project is mounted in the container. "
        "Defaults to '/work'.",
    )
    env_vars: dict[str, str] | None = Field(
        default=None,
        description="Environmental variables to set in the container.",
    )
    gpus: bool = Field(
        default=False,
        description="Whether to make NVIDIA GPUs available in the container.",
    )
    args: list[str] | None = Field(
        default=None, description="Extra arguments passed to 'apptainer exec'."
    )

    @model_validator(mode="after")
    def check_image_or_path(self) -> "ApptainerEnvironment":
        if bool(self.image) == bool(self.path):
            raise ValueError(
                "An Apptainer environment must define either 'image', naming "
                "an image to run in, or 'path', naming a definition file to "
                "build one from"
            )
        return self


class REnvironment(ComposableEnvironment):
    kind: Literal["renv"] = "renv"
    path: str = Field(
        description="Path to the project's DESCRIPTION file. The renv lock "
        "file is created next to it."
    )
    r: str | None = Field(
        default=None,
        description="R version to use, e.g., '4.5'. Defaults to the one in "
        "the renv lock file.",
    )
    prefix: str | None = Field(
        default=None, description="Path at which to create the environment."
    )


class JuliaEnvironment(ComposableEnvironment):
    kind: Literal["julia"] = "julia"
    path: str = Field(description="Path to the Julia project's Project.toml.")
    julia: str = Field(description="Julia version to use.")


class MatlabPath(Model):
    path: str = Field(description="Directory, relative to the project.")
    recursive: bool = Field(
        default=True,
        description="Whether its subdirectories go on the path too, as "
        "MATLAB's genpath adds them.",
    )
    exclude: list[str] | None = Field(
        default=None,
        description="Subdirectories of a recursive one to leave off.",
    )


class MatlabEnvironment(Environment):
    kind: Literal["matlab"] = "matlab"
    release: str | list[str] | None = Field(
        default=None,
        description="MATLAB release to run with, e.g., 'R2025b', or those "
        "allowed, e.g., '>=R2024b,<R2026a' or a list of either, which is "
        "locked to one: the one locked before while it's allowed, else the "
        "newest installed, else the newest. Defaults to the one on the "
        "PATH, which isn't locked.",
    )
    products: list[str] | None = Field(
        default=None,
        description="MATLAB products, e.g., toolboxes, needed, as MathWorks "
        "names them, e.g., 'Optimization Toolbox'.",
    )
    add_path: str | list[str | MatlabPath] | None = Field(
        default=None,
        description="The project's own directories to put on MATLAB's "
        "path, e.g., its code or a Git submodule, each with its "
        "subdirectories unless it says 'recursive: false'.",
    )
    packages: list[str] | None = Field(
        default=None,
        description="Packages to install, e.g., 'chebfun', 'cvx@2.2.2', "
        "'owner/repo' for a GitHub repository's, or one pinned to a commit "
        "with '@' and its full hash. Calkit locks them, so stages rerun "
        "only when what's installed changes.",
    )
    channels: list[str] | None = Field(
        default=None,
        description="mip channels to find packages in after mip-org/core, "
        "e.g., 'mip-org/labs'.",
    )


class OctaveEnvironment(Environment):
    kind: Literal["octave"] = "octave"
    octave: str | None = Field(
        default=None,
        description="Octave version to run with, e.g., '10.3.0'. Defaults "
        "to the one on the PATH, which isn't locked.",
    )
    add_path: str | list[str | MatlabPath] | None = Field(
        default=None,
        description="The project's own directories to put on Octave's "
        "path, each with its subdirectories unless it says 'recursive: "
        "false'.",
    )
    packages: list[str] | None = Field(
        default=None,
        description="Packages from Octave's package index, e.g., 'signal' "
        "or 'signal@1.4.9'. Calkit locks them, so stages rerun only when "
        "what's installed changes.",
    )


class MatlabDockerEnvironment(Environment):
    kind: Literal["matlab-docker"] = "matlab-docker"
    version: str | None = Field(
        default=None, description="MATLAB version to use."
    )
    products: list[str] | None = Field(
        default=None, description="MATLAB products (toolboxes) required."
    )


class SlurmEnvironment(Environment):
    kind: Literal["slurm"] = "slurm"
    host: str = Field(
        default="localhost",
        description="Host on which to submit jobs, over SSH if not localhost.",
    )
    default_options: list[str] | None = Field(
        default=None, description="Options passed to sbatch by default."
    )
    default_setup: list[str] | None = Field(
        default=None,
        description="Commands run at the start of every job script.",
    )
    inputs: list[RelativeChildPathString | EnvVarInput] | None = Field(
        default=None,
        # 'deps' is the name this was published under on Docker
        # environments, and extra keys on an environment are ignored rather
        # than refused, so a project still spelling it that way would
        # otherwise go silently untracked. Accepted, not documented: one
        # name for one thing.
        validation_alias=AliasChoices("inputs", "deps"),
        description="Files in the project that 'default_setup' reads, e.g., "
        "a setup script it sources. Added as an input to every stage using "
        "this environment, so editing one reruns them. Must be inside the "
        "project: a stage can't depend on something the repo doesn't carry.",
    )
    max_concurrent_jobs: int | None = Field(
        default=None,
        ge=1,
        description="How many of this project's jobs may sit in the queue "
        "(running or pending) at once. Submissions beyond the limit wait for "
        "a slot, so an iterated stage does not flood a shared cluster's queue "
        "with every one of its jobs at the same time. Null means no limit.",
    )
    requirements: list[RequirementType] = Field(
        default=[],
        description="What must be true of this machine before stages run on "
        "it: apps on PATH, environmental variables, setup steps, and "
        "constraints on properties like CPU count. Checked on the machine "
        "this environment names, which is not necessarily this one.",
    )


class PBSEnvironment(Environment):
    kind: Literal["pbs"] = "pbs"
    host: str = Field(
        default="localhost",
        description="Host on which to submit jobs, over SSH if not localhost.",
    )
    default_options: list[str] | None = Field(
        default=None, description="Options passed to qsub by default."
    )
    default_setup: list[str] | None = Field(
        default=None,
        description="Commands run at the start of every job script.",
    )
    inputs: list[RelativeChildPathString | EnvVarInput] | None = Field(
        default=None,
        # 'deps' is the name this was published under on Docker
        # environments, and extra keys on an environment are ignored rather
        # than refused, so a project still spelling it that way would
        # otherwise go silently untracked. Accepted, not documented: one
        # name for one thing.
        validation_alias=AliasChoices("inputs", "deps"),
        description="Files in the project that 'default_setup' reads, e.g., "
        "a setup script it sources. Added as an input to every stage using "
        "this environment, so editing one reruns them. Must be inside the "
        "project: a stage can't depend on something the repo doesn't carry.",
    )
    max_concurrent_jobs: int | None = Field(
        default=None,
        ge=1,
        description="How many of this project's jobs may sit in the queue "
        "(running or pending) at once. Null means no limit.",
    )
    requirements: list[RequirementType] = Field(
        default=[],
        description="What must be true of this machine before stages run on "
        "it: apps on PATH, environmental variables, setup steps, and "
        "constraints on properties like CPU count. Checked on the machine "
        "this environment names, which is not necessarily this one.",
    )


class HTCondorEnvironment(Environment):
    kind: Literal["htcondor"] = "htcondor"
    host: str = Field(
        default="localhost",
        description="Host on which to submit jobs, i.e., the access point, "
        "over SSH if not localhost.",
    )
    default_options: list[str] | None = Field(
        default=None,
        description="Submit commands used by default, e.g., "
        "'request_memory=4GB'.",
    )
    default_setup: list[str] | None = Field(
        default=None,
        description="Commands run at the start of every job.",
    )
    inputs: list[RelativeChildPathString | EnvVarInput] | None = Field(
        default=None,
        validation_alias=AliasChoices("inputs", "deps"),
        description="Files in the project that 'default_setup' reads, e.g., "
        "a setup script it sources. Sent with every job, and added as an "
        "input to every stage using this environment, so editing one reruns "
        "them.",
    )
    max_concurrent_jobs: int | None = Field(
        default=None,
        ge=1,
        description="How many of this project's jobs may sit in the queue "
        "(running or pending) at once. Null means no limit.",
    )
    osdf_dir: str | None = Field(
        default=None,
        description="Directory on the access point served by the Open "
        "Science Data Federation, e.g., '/ospool/ap40/data/$USER'. Images "
        "are put there, so machines running jobs get cached copies, rather "
        "than each job being sent one.",
    )
    requirements: list[RequirementType] = Field(
        default=[],
        description="What must be true of the access point before stages "
        "run, e.g., apps on PATH. Not checked on the machines jobs run on, "
        "which are chosen with 'default_options'.",
    )


# Properties of a machine that a ``system`` environment can pin. A closed set
# rather than any key from ``calkit describe system``, so editors can offer
# them and a typo is reported instead of silently locking nothing. Kebab-case
# like the rest of calkit.yaml; ``calkit.environments`` maps these onto the
# snake_case keys ``get_system_info`` returns.
SystemLockProperty = Literal[
    "os",
    "os-version",
    "platform",
    "machine",
    "processor",
    "hostname",
    "machine-id",
    "cpu-count",
    "memory-gb",
    "python-version",
    "calkit-python-version",
    "python-implementation",
    "git-version",
    "docker-version",
    "conda-version",
    "mamba-version",
    "uv-version",
    "pixi-version",
    "julia-version",
    "juliaup-version",
    "rscript-version",
    "brew-version",
]
# Any other app's version, as reported by '<app> --version', or any version
# to a given precision
AppVersionLockProperty = Annotated[
    str,
    Field(
        pattern=(
            r"^[A-Za-z0-9][A-Za-z0-9_.+-]*-version"
            r"(-major|-minor|-patch|-full)?$"
        )
    ),
]


class SystemEnvironment(Environment):
    """The machine as it is, with nothing built, installed, or isolated.

    An escape hatch for software Calkit doesn't manage, e.g., a site-wide
    module system or a hand-built toolchain. Nothing is pinned by default,
    since opting out of isolation is the whole point of this kind, so
    ``lock`` is how a project says which properties of the machine its
    results actually depend on.

    Locked properties are recorded in the environment's lock file, which
    stages depend on, the first time the environment is checked. A
    property added to ``lock`` later is recorded from the first machine
    matching the rest. After that, the lock is not rewritten when the
    project moves to a machine where they differ, so stages that are up
    to date stay up to date.
    Checking the environment there warns about the difference, and a stage
    that needs to run is skipped by ``calkit run``, since its result would
    not be comparable with the existing ones. To make the new machine the
    one results come from, run ``calkit update env -n NAME --lock``, which
    updates the lock and invalidates the stages that depend on it. With
    ``relock: auto``, that happens on its own, for results that should
    follow the machine.

    ``requirements`` is the other half, and answers a different question.
    It says what must be *true* of this machine---apps that must be
    installed, variables that must be set, at least this many CPUs---and
    is checked before anything runs, on the machine the environment names.
    A stage whose requirements aren't met there is skipped, keeping its
    outputs, while a locked property records what results were computed
    with. One gates, the other pins, so a property that matters both ways
    is written in both places.

    ``default_setup`` is what has to be *done* on this machine before a
    stage can run: sourcing a site setup script, loading modules, putting a
    hand-built toolchain on the ``PATH``. It runs in the same shell as the
    stage's own command, so a variable it sets or a function it defines is
    in scope for the stage, whether or not it was exported---only a child
    process needs that. This is why it can't be a ``setup`` requirement:
    those run in a shell of their own and are cached, since they check
    whether something has been done rather than doing it every time.

    It is not recorded in the environment's lock file. The pipeline
    compiler merges it with each stage's own ``setup`` and writes the
    result beside the pipeline, which the stage depends on---so changing
    it reruns exactly the stages that run it, and not the ones whose
    ``env_default_setup`` means they never do.

    ``host`` names the machine. SSH is how a machine is reached, not a kind
    of environment, so there is no separate ``ssh`` kind: a system env whose
    host isn't this machine is reached over SSH, and one whose host is this
    machine runs here, the same way a SLURM env does. The built-in
    ``_system`` environment is shorthand for this kind on ``localhost``
    with nothing locked.

    ``machine_id`` says *which* machine, where ``host`` only says what it
    answers to. Names are renamed, resolve differently from different
    networks, and are reused; a project that means one particular machine
    can name it here instead and have that survive all of it. It replaces
    the name in deciding whether this is that machine, and is checked again
    on the far end when it isn't---so a host that has come to point at a
    different box is reported rather than run on. ``host`` is still what
    reaches it, so both are worth declaring for a machine that isn't this
    one. Run ``calkit describe system`` on a machine to read its ID.

    Declaring one says where to run, which is a separate question from
    whether results depend on the machine: moving a project to a new one
    and updating this need not invalidate everything computed on the old
    one. Whether it does is left to ``lock``, where ``machine-id`` is
    available for projects whose results really are machine-specific.

    ``wdir`` is the project's workspace on that host---the directory the
    stage runs in. It defaults to
    ``~/.calkit/workspaces/<hub>/<owner>/<name>``, so a project that just
    names a host lands somewhere predictable rather than having to spell
    out a path that is the same on every machine anyway. Qualified by hub
    and owner because a host is shared, and hidden because transfers check
    out with ``--force``: a path that looks like the user's own checkout is
    one whose edits would be silently destroyed.

    What moves in and out of that workspace is deliberately not declared
    here. An environment doesn't know which files a stage reads, so a list
    kept alongside it can fall behind the pipeline and quietly run against
    stale inputs; the paths are taken from the stage instead.
    """

    kind: Literal["system"] = "system"
    host: str = Field(
        default="localhost",
        description="Host on which to run. Reached over SSH unless it names "
        "this machine.",
    )
    machine_id: str | None = Field(
        default=None,
        description="Stable identifier of the machine to run on, as "
        "reported by 'calkit describe system'. Decides whether this is "
        "that machine, in place of matching 'host' by name; 'host' is "
        "still how the machine is reached when it isn't this one. Says "
        "where to run, not that results depend on the machine; lock "
        "'machine-id' for that.",
    )
    user: str | None = Field(
        default=None,
        description="User to connect as. Left to SSH by default, which "
        "resolves it from ~/.ssh/config or falls back to the current user.",
    )
    ssh_key: str | None = Field(
        default=None,
        description="Path to the SSH private key used to reach another "
        "host. Left to SSH and its agent by default.",
    )
    wdir: str | None = Field(
        default=None,
        description="The project's workspace on the host, in which stages "
        "run. A relative path is taken from the connecting user's home "
        "directory. Defaults to '.calkit/workspaces/<hub>/<owner>/<name>'.",
    )
    default_setup: list[str] | None = Field(
        default=None,
        description="Commands run in the same shell, before every stage "
        "that uses this environment, e.g., 'module load cuda' or a site "
        "setup script that exports compiler paths. Merged with each "
        "stage's own 'setup' when the pipeline is compiled and written "
        "beside it, which the stage depends on, so changing them reruns "
        "the stages that actually run them.",
    )
    shell: Literal["sh", "bash", "zsh"] = Field(
        default="bash",
        description="Shell in which setup commands run, both "
        "'default_setup' and a stage's own 'setup', together with the "
        "stage's command. Defaults to bash, since 'source' is a bashism "
        "and sourcing a setup script is the usual reason to have setup "
        "commands. Ignored when neither this environment nor any stage "
        "using it has setup commands. Setting it to anything but 'bash' "
        "is recorded in the environment's lock file, since unlike the "
        "commands themselves the shell isn't in the compiled command, so "
        "stages that run setup commands rerun when it changes.",
    )
    inputs: list[RelativeChildPathString | EnvVarInput] | None = Field(
        default=None,
        # 'deps' is the name this was published under on Docker
        # environments, and extra keys on an environment are ignored rather
        # than refused, so a project still spelling it that way would
        # otherwise go silently untracked. Accepted, not documented: one
        # name for one thing.
        validation_alias=AliasChoices("inputs", "deps"),
        description="Files in the project that 'default_setup' reads, e.g., "
        "a setup script it sources. Added as an input to every stage using "
        "this environment, so editing one reruns them. Must be inside the "
        "project: a stage can't depend on something the repo doesn't carry.",
    )
    lock: list[SystemLockProperty | AppVersionLockProperty] = Field(
        default=[],
        description="Properties of the machine this environment's results "
        "depend on, recorded the first time it is checked. Besides those "
        "listed, any app's version can be locked as '<app>-version', and "
        "any version is locked up to its patch part, or to another "
        "precision with '-major', '-minor', or '-full', e.g., "
        "'python-version-minor'. "
        "'relock' says what happens on a machine where they differ. Empty "
        "means nothing about the machine is pinned.",
    )
    relock: Literal["manual", "auto"] = Field(
        default="manual",
        description="What happens on a machine whose locked properties "
        "differ from the lock. 'manual' keeps the lock, and a stage that "
        "needs to run there is skipped by 'calkit run', and refused by "
        "'calkit xenv', until 'calkit update env --lock' is run. "
        "'auto' rewrites the lock, rerunning the stages that depend on it, "
        "for results that should follow the machine, e.g., ones that "
        "depend on the version of a tool Calkit doesn't manage.",
    )
    requirements: list[RequirementType] = Field(
        default=[],
        description="What must be true of this machine before stages run on "
        "it: apps on PATH, environmental variables, setup steps, and "
        "constraints on properties like CPU count. Checked on the machine "
        "this environment names, which is not necessarily this one.",
    )


# Any environment but a switch, for one a switch defines in place
InlineEnvironment = Annotated[
    ApptainerEnvironment
    | CondaEnvironment
    | DockerEnvironment
    | JuliaEnvironment
    | MatlabEnvironment
    | MatlabDockerEnvironment
    | OctaveEnvironment
    | PixiEnvironment
    | REnvironment
    | SlurmEnvironment
    | PBSEnvironment
    | HTCondorEnvironment
    | VenvEnvironment
    | UvEnvironment
    | UvVenvEnvironment
    | NpmEnvironment
    | BunEnvironment
    | NixEnvironment
    | TexLiveEnvironment
    | SystemEnvironment,
    Discriminator("kind"),
]


class SwitchOption(Model):
    """An environment a switch picks, and when."""

    model_config = ConfigDict(extra="forbid")
    when: Annotated[list[SwitchCondition], Field(min_length=1)] | None = Field(
        default=None,
        description="Conditions this machine must all meet for this "
        "option to be picked. Only the last option may leave it out, to "
        "be picked when no other is.",
    )
    use: str | InlineEnvironment = Field(
        description="Name of the environment to use, or its definition, "
        "e.g., 'kind: slurm', for one only this switch uses."
    )


class SwitchEnvironment(Environment):
    """One of several environments, picked by the machine Calkit runs on.

    ``switch`` lists the options in order, and the first whose ``when``
    conditions this machine all meets is picked. The last option can leave
    out ``when`` to be the default. Each condition is one ``name: value``
    pair:

    - ``app_exists``: an app on ``PATH``.
    - ``env_var_set``: an environmental variable that is set.
    - ``env_var_equals``: ``NAME=value`` for an environmental variable.
    - ``hostname_matches``: a glob the hostname matches, ignoring case.
    - ``os_is``: ``linux``, ``macos`` or ``windows``.
    - ``machine_id_equals``: this machine's ID, as
      ``calkit describe system`` shows it.
    - ``gpu_vendor_is``: ``amd``, ``nvidia`` or ``apple``, for one of the
      machine's GPUs.
    - ``gpu_arch_is``: one of the machine's GPUs' architecture, e.g.,
      ``gfx1201`` or ``sm_89``.
    - ``gpu_name_matches``: a glob one of the machine's GPUs' names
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
    named, e.g., ``use: {kind: slurm}``. It's named after the switch and
    its position, e.g., ``cluster.1`` for the first option, which is what
    ``calkit xenv -n`` and messages call it.

    The options are either all machines (``system``, ``slurm`` or
    ``pbs``), so the switch can be the outer half of a composite
    environment like ``cluster:py``, or all runtimes, e.g., one per
    operating system. An option can't be another switch, or ``_system``;
    to pick this machine as it is, define an environment with
    ``kind: system`` and use that.

    Stages depend on the switch's definition and its options', so editing
    them reruns those stages, but not on which option was picked, so
    moving between machines the switch covers doesn't. A stage whose
    switch picks nothing on this machine can't run here, and is skipped.

    An option's ``lock`` is part of the switch's too, so relocking the
    option, with ``relock: auto`` or ``calkit update env --lock``, reruns
    the switch's stages. The first time a switch is checked, its options
    with a ``host`` are locked from there. An option without one is locked
    the first time it's checked on its own machine, which reruns nothing,
    since only a machine taking up its option has changed.
    """

    kind: Literal["switch"] = "switch"
    switch: list[SwitchOption] = Field(
        min_length=1,
        description="Environments to pick from, tried in order.",
    )
    lock: list[SystemLockProperty | AppVersionLockProperty] = Field(
        default=[],
        description="Properties of the machine the picked environment runs "
        "on that results depend on, recorded the first time the switch is "
        "checked, as for a 'system' environment.",
    )
    relock: Literal["manual", "auto"] = Field(
        default="manual",
        description="What happens on a machine whose locked properties "
        "differ from the lock. 'manual' keeps the lock, and a stage that "
        "needs to run there is skipped by 'calkit run', and refused by "
        "'calkit xenv', until 'calkit update env --lock' is run. "
        "'auto' rewrites the lock, rerunning the stages that depend on it, "
        "for results that should follow the machine, e.g., ones that "
        "depend on the version of a tool Calkit doesn't manage.",
    )

    @field_validator("switch")
    @classmethod
    def check_default_is_last(
        cls, v: list[SwitchOption]
    ) -> list[SwitchOption]:
        for n, option in enumerate(v[:-1], start=1):
            if option.when is None:
                raise ValueError(
                    f"Option {n} has no 'when', so it would always be "
                    "picked; only the last option may leave it out"
                )
        return v

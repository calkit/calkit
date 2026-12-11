"""Models for what must be true of a machine for a project to run."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from calkit.models.base import Model


class RequirementAttrs(Model):
    """A requirement's properties, as written under ``{name: {...}}``.

    ``Requirement`` is this plus the name; the mapping form supplies the
    name as its key instead.
    """

    kind: Literal[
        "app",
        "env-var",
        "env-var-path",
        "setup",
        "aws-credentials",
        "calkit-config",
        "matlab",
        "font",
    ] = "app"
    check_command: str | None = None
    setup_command: str | None = None
    cache_ttl: str | int | None = None
    description: str | None = None
    default: str | None = None
    version_spec: str | None = None
    account_id: str | None = None
    profile: str | None = None
    search_paths: str | list[str] | None = None
    path: str | list[str] | None = None
    record: bool | Literal["hash"] = False
    release: str | list[str] | None = None
    products: list[str] | None = None
    notes: str | None = None


class Requirement(Model):
    """Something that must be true of a machine before the project runs.

    Seven kinds are supported:

    - ``app``: an executable that must be on ``PATH``, optionally
      satisfying a ``version_spec``. ``setup_command`` says how to install
      it, and is offered in place of any installer Calkit has for it.
    - ``env-var``: an environmental variable that must be defined.
      ``setup_command`` says how to get a value, e.g., a login flow that
      prints a token, and is offered before the value is asked for.
    - ``env-var-path``: an environmental variable holding a path that must
      exist, e.g., to a licensed app that can't be installed for the user.
      ``search_paths`` lists where it's usually found, to suggest.
      ``setup_command`` is offered when the search finds nothing.
    - ``setup``: a per-machine precondition that isn't a file---e.g.,
      the user must have authenticated a CLI like ``gh auth login``.
      A ``setup`` requirement declares ``check_command`` (a shell command
      whose exit code determines whether it is satisfied) and
      ``setup_command`` (run on a TTY when the user agrees, or printed
      as a fix-it command otherwise). To run either inside a project
      environment, prefix it with ``calkit xenv -n <env> --``.
      ``cache_ttl`` skips re-probing slow checks.
    - ``aws-credentials``: valid AWS credentials, optionally for a given
      ``account_id`` and ``profile``, checked with
      ``aws sts get-caller-identity``.
    - ``calkit-config``: a value that must be set in the user's Calkit
      configuration.
    - ``matlab``: MATLAB, optionally of a ``release`` and with
      ``products``, e.g., toolboxes, which are offered with ``mpm`` when
      missing.
    - ``font``: a font that must be installed. With a ``path``, it's font
      files in the project, found by file name in the machine's font
      folders, and what's missing is offered to be installed for the
      user. Without one, it's found by its family ``name``, e.g.,
      'Charis SIL', and can't be installed.

    These name a thing that must be present, so each has a ``name``. The
    properties of a machine that can't be installed, e.g., how many CPUs
    it has or what OS it runs, are constrained by giving the property as
    the ``kind`` instead, e.g., ``kind: cpu-count`` with a ``min``.
    """

    kind: Literal[
        "app",
        "env-var",
        "env-var-path",
        "setup",
        "aws-credentials",
        "calkit-config",
        "matlab",
        "font",
    ] = "app"
    name: str
    # ``setup``-kind field; ignored for other kinds.
    check_command: str | None = None
    setup_command: str | None = Field(
        default=None,
        description="Command that sets the requirement up, offered on a "
        "terminal and printed as the fix otherwise. For an 'app', it "
        "installs it, e.g., 'brew install colima', in place of any installer "
        "Calkit has for it. For an 'env-var', it's run before the value is "
        "asked for, e.g., 'claude setup-token'. For an 'env-var-path', it's "
        "offered when the search finds nothing.",
    )
    # ``cache_ttl`` is a duration string ('30m', '1h', '7d', '1w') or an
    # integer number of seconds. Setup requirements cache successful checks
    # by default for ``DEFAULT_SETUP_CACHE_TTL``; set ``cache_ttl: 0`` to
    # disable caching and re-probe every run.
    cache_ttl: str | int | None = None
    description: str | None = None
    # Allow a per-env-var default value to be set (used by ``check env-vars``).
    default: str | None = None
    version_spec: str | None = Field(
        default=None,
        description="Version specifier an 'app' must satisfy, e.g., '>=2.40'. "
        "A string requirement like 'git>=2.40' is shorthand for this.",
    )
    account_id: str | None = Field(
        default=None,
        description="AWS account ID that 'aws-credentials' must be for. "
        "Quote it so YAML keeps any leading zeros.",
    )
    profile: str | None = Field(
        default=None,
        description="AWS profile 'aws-credentials' are checked with, if not "
        "the default.",
    )
    search_paths: str | list[str] | None = Field(
        default=None,
        description="Glob patterns for where an 'env-var-path' is usually "
        "found, which may use `~` and environmental variables, e.g., "
        "`~/apps/MyApp_*/MyApp.exe`. Matches are suggested, and the version "
        "that sorts highest in a pattern comes first.",
    )
    path: str | list[str] | None = Field(
        default=None,
        description="Font files a 'font' needs installed, by their paths in "
        "the project, which may be folders or glob patterns, e.g., "
        "`fonts/CharisSIL-*.ttf`, so they can be installed where they're "
        "missing. Without one, the font is found by its family 'name'.",
    )
    record: bool | Literal["hash"] = Field(
        default=False,
        description="What a run records of an 'env-var' or 'env-var-path' "
        "value, which is never used to decide whether a stage is out of "
        "date: false (default) only that it was set, true the value, or "
        "'hash' its SHA-256, which a short or guessable value can be "
        "recovered from. Declare a value that changes outputs as an input "
        "instead.",
    )
    release: str | list[str] | None = Field(
        default=None,
        description="MATLAB release a 'matlab' requirement needs, e.g., "
        "'R2024b', or those it allows, e.g., '>=R2024b,<R2026a' or a list "
        "of either, the newest installed of which is used.",
    )
    products: list[str] | None = Field(
        default=None,
        description="MATLAB products, e.g., toolboxes, a 'matlab' "
        "requirement needs, as MathWorks names them, e.g., 'Parallel "
        "Computing Toolbox'.",
    )
    notes: str | None = None

    @model_validator(mode="after")
    def _check_search_paths(self) -> Requirement:
        if self.search_paths is not None and self.kind != "env-var-path":
            raise ValueError(
                f"A '{self.kind}' requirement can't have 'search_paths', "
                "since only an 'env-var-path' names a path to look for"
            )
        if (self.release or self.products) and self.kind != "matlab":
            raise ValueError(
                f"A '{self.kind}' requirement can't have 'release' or "
                "'products', since only a 'matlab' one is for MATLAB"
            )
        if self.path is not None and self.kind != "font":
            raise ValueError(
                f"A '{self.kind}' requirement can't have 'path', since only "
                "a 'font' gives its files in the project"
            )
        if self.kind == "font" and self.path is None and not self.name:
            raise ValueError(
                "A 'font' requirement needs its family 'name', its files' "
                "'path', or both"
            )
        if self.record and self.kind not in ("env-var", "env-var-path"):
            raise ValueError(
                f"A '{self.kind}' requirement can't have 'record', since "
                "only an env var's value is recorded"
            )
        return self


class SetupRequirement(Requirement):
    """A ``setup`` requirement, whose ``name`` may be omitted.

    Without a ``name``, Calkit derives a stable ``setup-<hash>`` one from
    ``check_command``.
    """

    kind: Literal["setup"] = "setup"  # pyright: ignore[reportIncompatibleVariableOverride]
    name: str | None = None  # type: ignore[assignment]


class MatlabRequirement(Requirement):
    """A ``matlab`` requirement, whose ``name`` may be omitted."""

    kind: Literal["matlab"] = "matlab"  # pyright: ignore[reportIncompatibleVariableOverride]
    name: str | None = None  # type: ignore[assignment]


class FontRequirement(Requirement):
    """A ``font`` requirement, whose ``name`` may be omitted if it has a
    ``path``, in which case it's named after that."""

    kind: Literal["font"] = "font"  # pyright: ignore[reportIncompatibleVariableOverride]
    name: str | None = None  # type: ignore[assignment]


class AwsCredentialsRequirement(Requirement):
    """An ``aws-credentials`` requirement, whose ``name`` may be omitted."""

    kind: Literal["aws-credentials"] = "aws-credentials"  # pyright: ignore[reportIncompatibleVariableOverride]
    name: str | None = None  # type: ignore[assignment]


# Machine properties whose values are numbers, so they're constrained by
# range rather than by matching. Kebab-case like the rest of calkit.yaml;
# ``calkit.environments`` maps these onto the snake_case keys
# ``get_system_info`` returns.
SystemNumberProperty = Literal["cpu-count", "memory-gb"]

# Machine properties whose values are strings. ``*-version`` properties of
# installed tools are deliberately absent: those are reachable as an ``app``
# requirement with a ``version_spec``, which is one way to say it rather
# than two. ``calkit-python-version`` is here because it describes the
# interpreter running Calkit, which need not be whatever ``python`` resolves
# to.
SystemValueProperty = Literal[
    "os",
    "os-version",
    "platform",
    "machine",
    "processor",
    "hostname",
    "machine-id",
    "calkit-python-version",
    "python-implementation",
    "gpu-name",
    "gpu-vendor",
    "gpu-arch",
]

# The GPU properties, each mapped onto its field of a GPU as
# ``calkit.get_gpus`` reports it. A machine can have several GPUs, e.g., an
# integrated one beside a discrete one, so a constraint on one of these is
# met when any GPU meets it.
GPU_PROPERTY_FIELDS = {
    "gpu-name": "name",
    "gpu-vendor": "vendor",
    "gpu-arch": "arch",
}


class SystemNumberRequirement(Model):
    """A bound on a numeric property of the machine.

    A property can't be installed, so there is nothing to name and nothing
    to fix: the check either passes on this machine or reports what it
    found against what was asked for.

    At least one of ``min`` and ``max`` must be given. To record a property
    that results depend on rather than constrain it, add it to a
    ``system`` environment's ``lock``.
    """

    kind: SystemNumberProperty = Field(
        description="Which numeric property of the machine to constrain."
    )
    min: float | None = Field(
        default=None, description="Smallest acceptable value, inclusive."
    )
    max: float | None = Field(
        default=None, description="Largest acceptable value, inclusive."
    )
    description: str | None = None

    @model_validator(mode="after")
    def _check_bounded(self) -> SystemNumberRequirement:
        if self.min is None and self.max is None:
            raise ValueError(
                f"Requirement on '{self.kind}' needs a 'min' or a 'max'; "
                "to depend on its value rather than constrain it, add it to "
                "the environment's 'lock'"
            )
        if self.min is not None and self.max is not None:
            if self.min > self.max:
                raise ValueError(
                    f"Requirement on '{self.kind}' has min {self.min} greater "
                    f"than max {self.max}, which nothing can satisfy"
                )
        return self


class SystemValueRequirement(Model):
    """A constraint on a string-valued property of the machine.

    ``equals`` matches exactly and ``matches`` as a glob, both
    case-insensitively, and a list of values means any of them will do.
    ``version_spec`` compares as a version, for properties like
    ``os-version`` and ``calkit-python-version`` where '>=' means
    something.

    ``gpu-name``, ``gpu-vendor`` ('amd', 'nvidia' or 'apple') and
    ``gpu-arch`` (e.g., 'gfx1201' or 'sm_89') describe the machine's GPUs,
    and are met when any one of them meets the constraint.

    At least one of ``equals``, ``matches`` and ``version_spec`` must be
    given. To record a property that results depend on rather than
    constrain it, add it to a ``system`` environment's ``lock``.
    """

    kind: SystemValueProperty = Field(
        description="Which property of the machine to constrain."
    )
    equals: str | list[str] | None = Field(
        default=None,
        description="Value the property must have, matched "
        "case-insensitively. A list means any one of them is acceptable.",
    )
    version_spec: str | None = Field(
        default=None,
        description="PEP 440 version specifier the property must satisfy, "
        "e.g., '>=3.11'. For properties that are versions.",
    )
    matches: str | list[str] | None = Field(
        default=None,
        description="Glob the property must match, case-insensitively, "
        "e.g., `*.cluster.edu` for a hostname. A list means any one of "
        "them.",
    )
    description: str | None = None

    @model_validator(mode="after")
    def _check_constrained(self) -> SystemValueRequirement:
        if (
            self.equals is None
            and self.version_spec is None
            and self.matches is None
        ):
            raise ValueError(
                f"Requirement on '{self.kind}' needs an 'equals', "
                "'matches' or 'version_spec'; to depend on its value rather "
                "than constrain it, add it to the environment's 'lock'"
            )
        return self


# Every shape a requirement can be written in. The mapping form
# ``{name: {...}}`` comes last so a flat dict is matched as the object it
# looks like rather than as a one-key mapping.
RequirementType = (
    str
    | SystemNumberRequirement
    | SystemValueRequirement
    | SetupRequirement
    | FontRequirement
    | AwsCredentialsRequirement
    | MatlabRequirement
    | Requirement
    | dict[str, RequirementAttrs | None]
)

# Pre-rename names, kept so existing imports keep working.
DependencyAttrs = RequirementAttrs
Dependency = Requirement
SetupDependency = SetupRequirement

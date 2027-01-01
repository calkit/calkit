"""Data models."""

from __future__ import annotations

import posixpath
import re
from datetime import date as date_type
from datetime import datetime, timedelta
from pathlib import PurePosixPath
from typing import Any, Literal, get_args

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    WithJsonSchema,
    computed_field,
    field_validator,
    model_validator,
)
from typing_extensions import Annotated

from calkit.calc import CalculationType
from calkit.core import normalize_orcid
from calkit.models.base import Model
from calkit.models.environments import (
    BunEnvironment,
    CondaEnvironment,
    DockerEnvironment,
    JuliaEnvironment,
    MatlabDockerEnvironment,
    MatlabEnvironment,
    NixEnvironment,
    NpmEnvironment,
    OctaveEnvironment,
    PBSEnvironment,
    PixiEnvironment,
    REnvironment,
    SlurmEnvironment,
    SwitchEnvironment,
    SystemEnvironment,
    TexLiveEnvironment,
    UvEnvironment,
    UvVenvEnvironment,
    VenvEnvironment,
)
from calkit.models.iteration import ParametersType
from calkit.models.pipeline import Pipeline
from calkit.models.requirements import (  # noqa: F401
    AwsCredentialsRequirement,
    Dependency,
    DependencyAttrs,
    FontRequirement,
    MatlabRequirement,
    Requirement,
    RequirementAttrs,
    RequirementType,
    SetupDependency,
    SetupRequirement,
    SystemNumberProperty,
    SystemNumberRequirement,
    SystemValueProperty,
    SystemValueRequirement,
)


class _ImportedFromProject(Model):
    # An unrecognized key is refused rather than dropped. These entries
    # exist to be trusted, and an untagged union silently ignoring what it
    # doesn't understand means a misspelled key, a key at the wrong level,
    # or two sources named at once all validate while saying less than
    # whoever wrote them meant. Stages already forbid extras for the same
    # reason.
    model_config = ConfigDict(extra="forbid")

    project: str
    path: str | None = None
    git_ref: str | None = Field(
        default=None,
        description=(
            "Branch, tag, or commit to follow when refreshing this. "
            "Optional: an entry that names none follows the project's "
            "default branch. The commit it resolves to is recorded in "
            ".calkit/imports.json."
        ),
    )
    date: date_type | None = Field(
        default=None, description="When the data was downloaded."
    )
    git_rev: str | None = Field(
        default=None,
        deprecated=True,
        description=(
            "Deprecated; recorded in .calkit/imports.json instead, with "
            "the other things a fetch resolves to."
        ),
    )
    filter_paths: list[str] | None = None
    description: str | None = Field(
        default=None,
        description=(
            "Where it came from, in words, for whatever the other fields "
            "can't say."
        ),
    )


class _ImportedFromUrl(Model):
    # An unrecognized key is refused rather than dropped. These entries
    # exist to be trusted, and an untagged union silently ignoring what it
    # doesn't understand means a misspelled key, a key at the wrong level,
    # or two sources named at once all validate while saying less than
    # whoever wrote them meant. Stages already forbid extras for the same
    # reason.
    model_config = ConfigDict(extra="forbid")

    url: str
    date: date_type | None = Field(
        default=None,
        description=(
            "When the data was downloaded. Optional: without it, the commit "
            "that added this entry says when, to within a commit."
        ),
    )
    description: str | None = Field(
        default=None,
        description=(
            "Where it came from, in words, for whatever the other fields "
            "can't say."
        ),
    )


class _ImportedFromDoi(Model):
    """Data published under a DOI, which is a citation, not just a link.

    Kept apart from a URL so it can be cited and resolved as a DOI rather
    than being one more address that happens to start with https.
    """

    # An unrecognized key is refused rather than dropped. These entries
    # exist to be trusted, and an untagged union silently ignoring what it
    # doesn't understand means a misspelled key, a key at the wrong level,
    # or two sources named at once all validate while saying less than
    # whoever wrote them meant. Stages already forbid extras for the same
    # reason.
    model_config = ConfigDict(extra="forbid")

    doi: str = Field(
        description=(
            "The DOI, e.g. 10.5281/zenodo.1234567. A https://doi.org/ or "
            "doi: prefix is accepted and stripped."
        )
    )
    date: date_type | None = Field(
        default=None, description="When the data was downloaded."
    )

    @field_validator("doi")
    @classmethod
    def _normalize_doi(cls, v: str) -> str:
        # Stored bare, so citing it and resolving it both start from one
        # form. Anything that isn't a DOI is refused rather than kept as a
        # string that merely sits under the ``doi`` key: that would make the
        # entry look citable when it isn't.
        bare = re.sub(
            r"^(https?://(dx\.)?doi\.org/|doi:)",
            "",
            v.strip(),
            flags=re.IGNORECASE,
        )
        if not re.fullmatch(r"10\.\d{4,9}/\S+", bare):
            raise ValueError(
                f"doi must look like 10.5281/zenodo.1234567 (got {v!r})"
            )
        return bare

    description: str | None = Field(
        default=None,
        description=(
            "Where it came from, in words, for whatever the other fields "
            "can't say."
        ),
    )


class _ImportedFromGit(Model):
    """Data from a Git repo that isn't a Calkit project.

    Written flat, the way a project source is: everything here is already
    inside ``imported_from``, and the source-naming key beside it says
    what ``path`` is a path within, so nesting adds a level without
    adding clarity.
    """

    # See the note on the other variants
    model_config = ConfigDict(extra="forbid")
    git_repo_url: str = Field(
        description="Clone URL of the repo the data came from."
    )
    path: str | None = Field(
        default=None,
        description="Path within that repo, if it isn't the whole thing.",
    )
    git_ref: str | None = Field(
        default=None,
        description=(
            "Branch, tag, or commit to follow when refreshing this, e.g., "
            "'main'. Optional: an entry that names none is refreshed from "
            "the repo's default branch. The commit it resolves to is "
            "recorded in .calkit/imports.json, so the entry says both what "
            "it tracks and what it got."
        ),
    )
    git_rev: str | None = Field(
        default=None,
        deprecated=True,
        description=(
            "Deprecated; the commit an import resolved to is recorded in "
            ".calkit/imports.json, which is committed alongside it. Still "
            "read for entries written before the split, and moved across "
            "the next time 'calkit sync import' runs."
        ),
    )
    date: date_type | None = Field(
        default=None, description="When the data was downloaded."
    )
    description: str | None = Field(
        default=None,
        description=(
            "Where it came from, in words, for whatever the other fields "
            "can't say."
        ),
    )

    @field_validator("git_rev")
    @classmethod
    def _check_rev_is_a_hash(cls, v: str | None) -> str | None:
        # Abbreviated hashes are fine -- Git resolves them -- but a name is
        # not a revision, and accepting one here would quietly make the
        # import irreproducible. A branch belongs in 'git_ref', which is
        # where something that moves is meant to be written.
        if v is None:
            return v
        if not re.fullmatch(r"[0-9a-fA-F]{7,40}", v):
            raise ValueError(
                f"git_rev must be a commit hash, not a branch or tag "
                f"(got {v!r}); a branch or tag to follow goes in 'git_ref'"
            )
        return v


class _Person(Model):
    """A person credited with producing something in the project.

    Extra keys are refused rather than ignored: a mistyped ``oricd``, or a
    ``with_ai`` on something that doesn't take one, should say so instead of
    vanishing and leaving the author thinking they recorded it.
    """

    model_config = ConfigDict(extra="forbid")

    email: str | None = Field(
        default=None, description="Email address of the person."
    )
    name: str | None = Field(
        default=None, description="Their name, if worth recording here."
    )
    with_ai: str | list[str] | None = Field(
        default=None,
        description=(
            "Generative AI tools this person used, e.g. 'Claude Opus 5'. "
            "Recorded against the person rather than the file, so a "
            "disclosure can't exist without someone answering for it."
        ),
    )
    orcid: str | None = Field(
        default=None,
        description=(
            "Their ORCID, which identifies them globally rather than only "
            "within this project. Accepted bare or as a full URL."
        ),
    )

    @field_validator("email")
    @classmethod
    def _check_email(cls, v: str | None) -> str | None:
        # A light check only: a full RFC 5322 parse refuses addresses that
        # get mail. What matters is that an empty or mangled value can't
        # count as identifying someone, which it would otherwise do here.
        if v is None:
            return v
        v = v.strip()
        local, at, domain = v.partition("@")
        if not (local and at and domain):
            raise ValueError(
                f"email must look like name@example.org (got {v!r})"
            )
        return v

    @field_validator("with_ai")
    @classmethod
    def _check_with_ai(
        cls, v: str | list[str] | None
    ) -> str | list[str] | None:
        # A disclosure that names nothing discloses nothing, and would read
        # to a later tool as "used AI, tool unknown". Omitting the key is
        # how to say no tool was used.
        if v is None:
            return v
        tools = [v] if isinstance(v, str) else v
        if not tools or any(not t.strip() for t in tools):
            raise ValueError(
                "with_ai names the tool(s) used, e.g. 'Claude Opus 5'; omit "
                "it if none were"
            )
        return v

    @field_validator("orcid")
    @classmethod
    def _normalize_orcid(cls, v: str | None) -> str | None:
        # Stored as the resolvable URL, which is the form CITATION.cff and
        # RO-Crate both want, so neither has to guess at a bare identifier.
        if v is None:
            return v
        return normalize_orcid(v)

    @model_validator(mode="after")
    def _check_identifiable(self) -> _Person:
        # A name alone doesn't say which of the several people with it this
        # is, so credit has to rest on something resolvable. Either one is
        # enough, and an ORCID is the better of the two.
        if self.email is None and self.orcid is None:
            raise ValueError("A person needs an email or an ORCID, or both")
        return self


class _CalkitObject(Model):
    path: str = Field(
        description="Path to the file, relative to the project root."
    )
    title: str | None = Field(
        default=None, description="A human-readable title."
    )
    description: str | None = Field(
        default=None, description="A longer description."
    )
    stage: str | None = Field(
        default=None,
        description="Name of the pipeline stage that produces this.",
    )


# Every place an artifact can have come from. One union shared by every
# artifact that can be imported, so they all accept the same forms.
class _ImportedFromDescription(Model):
    """Data whose origin can be stated but not resolved.

    Some things arrive by other means --- emailed by a person, provided
    by a company, handed over on a drive. There is no URL, DOI, repo or
    project to point at, and recording that in words is better than
    recording nothing. Weaker provenance than the others, deliberately:
    it says where something came from without saying how to get it again,
    so anyone reading it knows they have a name to ask rather than an
    address to fetch.
    """

    # See the note on the other variants
    model_config = ConfigDict(extra="forbid")
    description: str = Field(
        description=(
            "Where it came from, in words, for an origin that can be "
            "stated but not resolved, e.g. 'Emailed by "
            "someone@example.com' or 'Provided by Acme, Inc.'"
        )
    )
    date: date_type | None = Field(
        default=None, description="When the data was received."
    )


def _normalize_imported_from(v: object) -> object:
    """Accept the shorthands people reach for, in the canonical shape.

    A bare string is a URL or a DOI --- writing ``imported_from:
    https://doi.org/10.5281/zenodo.123`` is the obvious thing to do, and
    telling which it is is the same job ``calkit import path`` already
    does when it reads a source off the command line.

    A Git source nested under ``git`` is refused rather than read. There
    is one way to write each source; a second spelling accepted quietly
    is one that never goes away.
    """
    if isinstance(v, str):
        from calkit.provenance import source_from_location

        try:
            return source_from_location(v)
        except ValueError:
            # Not something we can place; leave it to fail with the
            # union's own message rather than a less specific one
            return v
    if isinstance(v, dict) and "git" in v:
        raise ValueError(
            "a Git source is written flat, as 'git_repo_url' with 'path' "
            "and 'git_ref', the way a project source is --- not nested "
            "under 'git'"
        )
    return v


ImportedFromType = Annotated[
    _ImportedFromProject
    | _ImportedFromUrl
    | _ImportedFromDoi
    | _ImportedFromGit
    | _ImportedFromDescription,
    BeforeValidator(_normalize_imported_from),
]

_IMPORTED_FROM_DESCRIPTION = "Where this came from, if imported."


def _exclusive_with_imported_from(made_key: str) -> dict:
    """JSON schema refusing ``imported_from`` together with ``made_key``.

    Mirrors the model validator, so the published schema doesn't advertise
    a combination the validator then rejects. Both keys have to be present
    and non-null to trip it, which is what the validator checks too: a key
    written as ``null`` is the same as one left out.
    """
    return {
        "not": {
            "required": ["imported_from", made_key],
            "properties": {
                "imported_from": {"type": "object"},
                made_key: {"type": ["object", "array"]},
            },
        }
    }


def _refuse_empty_people(key: str, v: object) -> object:
    # An empty list claims nobody, which isn't the same as saying nothing:
    # it would count as provenance while naming no one. Leave the key out
    # instead, or name at least one person.
    if isinstance(v, list) and not v:
        raise ValueError(
            f"{key} cannot be an empty list; omit it or name at least one "
            "person"
        )
    return v


class _AuthoredArtifact(_CalkitObject):
    """An artifact that may need attributing to whoever produced it.

    What's recorded here is a claim, not proof of one: calkit.yaml is
    hand-authored, so nothing in it is verified by having been written down.
    That's worth being explicit about wherever it's shown to a reader, and
    it's why hashes and signatures aren't among these fields -- they'd read
    as evidence while being just as hand-authored as the rest.

    Something made here can equally have been obtained from elsewhere, so
    every artifact that can be attributed takes the same ``imported_from``
    forms, and the two are exclusive: made here or got from there, not both.
    """

    model_config = ConfigDict(
        json_schema_extra=_exclusive_with_imported_from("created_by")
    )
    created_by: _Person | list[_Person] | None = Field(
        default=None,
        description=(
            "Who created this primary artifact here, e.g., collected or "
            "measured the data, drew the figure, or took the photo, rather "
            "than it being produced by the pipeline or obtained from "
            "elsewhere. A primary artifact has no upstream source to point "
            "at, so naming who produced it is the only way to tell it apart "
            "from one whose provenance was never recorded. Each person "
            "discloses the generative AI tools they used via ``with_ai``."
        ),
    )
    imported_from: ImportedFromType | None = Field(
        default=None, description=_IMPORTED_FROM_DESCRIPTION
    )

    @field_validator("created_by", mode="before")
    @classmethod
    def _check_created_by(cls, v: object) -> object:
        return _refuse_empty_people("created_by", v)

    @model_validator(mode="after")
    def _check_not_both_made_and_imported(self) -> _AuthoredArtifact:
        # Something is either what you produced or what you got; an entry
        # claiming both has one of the two wrong.
        if self.created_by is not None and self.imported_from is not None:
            raise ValueError(
                "An artifact made here cannot also be imported from elsewhere"
            )
        return self


class Dataset(_AuthoredArtifact):
    """A dataset, whether computed, collected here, or obtained elsewhere.

    Data someone collected or measured for this project is a primary
    artifact, and ``created_by`` names them, since there is nothing
    upstream to point at. Data from elsewhere records ``imported_from``.
    """


class ImportedDataset(Dataset):
    """A dataset known to have been imported, so ``imported_from`` is required.

    Otherwise the same as ``Dataset``, which already takes ``imported_from``
    and refuses a malformed one. ``ProjectInfo`` validates every dataset as
    a ``Dataset``; this is for callers holding one they know was imported
    and wanting that checked, e.g., the hub's create-dataset route.

    Required through a validator rather than by redeclaring the field
    without a default, which type checkers reject as an override that drops
    the parent's default.
    """

    @model_validator(mode="after")
    def _require_imported_from(self) -> ImportedDataset:
        if self.imported_from is None:
            raise ValueError("An imported dataset must say where it came from")
        return self


class MiscArtifact(_AuthoredArtifact):
    """A path worth attributing that isn't one of the typed artifacts.

    Most files in a project are neither a dataset nor a figure nor a paper:
    a photograph, a slide someone drew, a config a colleague sent over. They
    still have an origin, and without somewhere to record it the honest
    answer is missing rather than merely absent.
    """


class Figure(_AuthoredArtifact):
    """A figure, usually produced by a pipeline stage.

    Carries attribution for the ones that aren't: a schematic drawn by hand
    or laid out with a generative AI tool has no stage to point at, and is
    exactly the kind of thing a reader wants told. One obtained from
    elsewhere records ``imported_from`` instead, like a dataset does.
    """


class Result(_CalkitObject):
    """A finding the project produced: a value, a table, a map, or a file.

    Like the other artifacts, a result is identified by its path, but unlike
    them several results can share one file, e.g., a mean and a standard
    deviation both read out of one summary file. ``key`` is what tells those
    apart, so the identity is really the ``(path, key)`` pair. Which part of
    a file a result refers to is left open on purpose: other forms of
    addressing can be added without reshaping what a result is.
    """

    key: str | None = Field(
        default=None,
        description="Which value within the file this result refers to, "
        "e.g., 'metrics.mean'. Omit it when the result is the whole file.",
    )
    name: str | None = Field(
        default=None,
        description="A short handle for referring to this result, which "
        "stays stable if the file is renamed. Optional, since the path and "
        "key already identify it.",
    )


class Table(_CalkitObject):
    """Tabular data, whether it's the finding itself or how one is shown.

    Identified by path, like the other artifacts, and cited that way.

    Declaring one is optional: evidence says what it points at inline via
    ``kind``, so an entry here is only needed when the table is worth a title
    and a description of its own.

    Deliberately nothing beyond the shared artifact fields yet. A ``name``,
    for referring to a table symbolically, and ``columns`` both want to exist
    eventually, but neither has anything reading it today, and columns need
    per-column types and units that belong with symbol metadata rather than
    being invented separately here. Both are free to add later; a field
    shipped early is not free to remove.
    """


# Folders whose Markdown and Quarto files are documents without being
# declared
DOCUMENT_FOLDER_NAMES = ("docs", "documentation", "notes")
FOLDER_DOCUMENT_EXTENSIONS = (".md", ".markdown", ".qmd")
# Sources a stage builds that are documents without being declared
STAGE_DOCUMENT_EXTENSIONS = (".tex", ".typ", ".qmd", ".md", ".markdown")


def is_detected_document(path: str, staged: bool = False) -> bool:
    """Whether a document is found without being declared: in one of the
    usual folders of them, or, if a stage builds it, as that stage's
    source.
    """
    import posixpath

    parts = posixpath.normpath(path).split("/")
    ext = posixpath.splitext(path)[1].lower()
    if any(p.startswith((".", "_")) for p in parts):
        return False
    if (
        len(parts) > 1
        and parts[0] in DOCUMENT_FOLDER_NAMES
        and ext in FOLDER_DOCUMENT_EXTENSIONS
    ):
        return True
    return staged and ext in STAGE_DOCUMENT_EXTENSIONS


class Document(_CalkitObject):
    """A document not yet labeled a publication or presentation, declared
    when it needs a description, or when nothing else would find it, since
    one in a usual folder of them, e.g., ``docs``, or built by a stage is
    found without being declared.

    Its format is read from its extension, e.g., ``.tex`` for LaTeX or
    ``.qmd`` for Quarto. Labeling it moves its entry into ``publications``
    or ``presentations``.
    """

    stage: str | None = Field(
        default=None,
        description=(
            "Name of the pipeline stage that builds it, e.g., a source "
            "file into a PDF, or that produces it."
        ),
    )


PresentationKind = Literal["slides", "poster"]


class Presentation(_CalkitObject):
    kind: PresentationKind | None = Field(
        default=None, description="What kind of presentation this is."
    )


PublicationKind = Literal[
    "journal-article",
    "conference-paper",
    "proposal",
    "report",
    "blog",
    "book",
    "thesis",
    "phd-thesis",
]


class PublicationReview(Model):
    """A review of a publication, e.g., by a peer reviewer."""

    path: str = Field(
        description="Path to the review, a Markdown file whose comments are "
        'numbered items under a heading containing "comments".'
    )


class Publication(_CalkitObject):
    """A publication the project produced, or one it builds upon.

    Whether it has been published is not written down but derived: a
    publication of record has a DOI, so ``is_published`` is true exactly
    when ``doi`` is set, and reads the same on the hub and in the CLI.
    """

    # Note posters are presentations, not publications, since they are
    # presented rather than published, and carry no DOI or venue of record.
    # Optional since publications can be created without a kind, e.g., by
    # ``calkit overleaf sync``, whose ``--kind`` option has no default.
    kind: PublicationKind | None = None
    doi: str | None = Field(
        default=None,
        description=(
            "This publication's own DOI, once it has one. Setting it is "
            "what marks the publication as published."
        ),
    )
    # Distinct from ``doi`` above, which is this publication's own: a paper
    # pulled in from an archive to be cited or built upon records where it
    # was got from here, the same way a dataset does.
    imported_from: ImportedFromType | None = Field(
        default=None, description=_IMPORTED_FROM_DESCRIPTION
    )
    reviews: list[PublicationReview] = Field(
        default_factory=list,
        description="Reviews of this publication, whether written in this "
        "project or received.",
    )

    @model_validator(mode="before")
    @classmethod
    def _read_legacy_keys(cls, data: object) -> object:
        # ``is_published`` used to be a plain field, so older calkit.yaml
        # files may still write it. It's accepted and dropped rather than
        # refused: extra keys are ignored by default anyway, and the
        # computed property below is the only reading of it. A written
        # ``true`` with no DOI isn't honored, since a claim with nothing
        # resolvable behind it is exactly what the derivation replaces.
        #
        # ``type`` is the spelling the web app wrote before it was renamed to
        # ``kind``, so publications created there still have it on disk.
        if not isinstance(data, dict):
            return data
        data = {k: v for k, v in data.items() if k != "is_published"}
        if not data.get("kind") and data.get("type") in get_args(
            PublicationKind
        ):
            data["kind"] = data.pop("type")
        return data

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_published(self) -> bool:
        return self.doi is not None


class ReferenceValue(Model):
    """A value a document quotes from a reference, and where and in what
    context the reference uses it.

    A document cites it with ``\\ckrefval{<citation key>}{<name>}``, which
    is checked against the reference's PDF.
    """

    value: float | int | str = Field(
        description="The value, as the reference gives it, e.g., 0.1 or "
        "'12.5%'."
    )
    page: int | None = Field(
        default=None,
        ge=1,
        description="The page of the reference's PDF it's on, counting "
        "from 1, which may differ from the number printed on the page.",
    )
    context: str | None = Field(
        default=None,
        description="The passage the value is used in, copied from the "
        "reference, which is how it's found and checked; spacing and case "
        "don't have to match.",
    )
    description: str | None = Field(
        default=None, description="What the value is."
    )


def _reference_files_by_key(v: object) -> object:
    """A collection's files by citation key, reading the list of key and
    path Calkit wrote before.
    """
    from calkit.references.values import get_reference_files

    if isinstance(v, list):
        return get_reference_files({"files": v})
    return v


class ReferenceCollection(Model):
    path: str
    files: Annotated[
        dict[str, str],
        BeforeValidator(_reference_files_by_key),
        # Editors validating calkit.yaml accept the list Calkit wrote before
        WithJsonSchema(
            {
                "anyOf": [
                    {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                    },
                    {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "key": {"type": "string"},
                                "path": {"type": "string"},
                            },
                            "required": ["key", "path"],
                        },
                    },
                ]
            }
        ),
    ] = Field(
        default={},
        description="PDFs of the collection's entries, by citation key, "
        "relative to the project.",
    )
    values: dict[str, dict[str, ReferenceValue]] = Field(
        default={},
        description="Values documents quote from the collection's entries, "
        "by citation key, and then by a name unique within the entry.",
    )


class Software(Model):
    title: str
    path: str
    description: str


class Notebook(Model):
    """A Jupyter notebook.

    Unlike the other objects, a notebook entry can be created just to record
    which environment it runs in (by ``calkit update notebook-env``), so
    ``title`` is optional here.
    """

    path: str
    title: str | None = None
    description: str | None = None
    stage: str | None = None
    environment: str | None = Field(
        default=None,
        description="Name of the environment in which to run this notebook, "
        "if it is not part of the pipeline.",
    )
    imported_from: ImportedFromType | None = Field(
        default=None,
        description=(
            "Where this came from, if it was taken from somewhere else. "
            "Notebooks are usually written by a project's own authors, so "
            "there is no 'calkit import notebook'; this is here so an "
            "entry that does say where it came from is kept rather than "
            "dropped, and so 'calkit sync import' can refresh it."
        ),
    )


class ProcedureInput(Model):
    """An input that might be entered while running a procedure.

    Attributes
    ----------
    name : str
        The name of the input. This will be displayed to the user at the
        prompt like 'Enter {name}:'. Note the column name for the log is the
        key used to identify this input, and they can be different.
    dtype : 'int', 'bool', 'str', or 'float'
        The datatype of the input.
    units : str
        Units of the input value.
    description : str
        Optional longer description of the input.
    """

    name: str | None = None
    dtype: Literal["int", "bool", "str", "float"] | None = None
    units: str | None = None
    description: str | None = None


class ProcedureStep(Model):
    summary: str
    details: str | None = None
    cmd: str | None = None
    wait_before_s: float | None = None
    wait_after_s: float | None = None
    inputs: dict[str, ProcedureInput] | None = None


class Timedelta(Model):
    days: float | None = None
    seconds: float | None = None
    microseconds: float | None = None
    milliseconds: float | None = None
    minutes: float | None = None
    hours: float | None = None
    weeks: float | None = None

    def to_py_timedelta(self) -> timedelta:
        return timedelta(**self.model_dump())


class Procedure(Model):
    """A procedure, typically executed by a human, written out in full."""

    # Mirrors ``ProcedureFile``'s refusal of inline keys, so the published
    # schema rejects the combination the validator does
    model_config = ConfigDict(
        json_schema_extra={"not": {"required": ["path"]}}
    )
    title: str
    description: str
    steps: list[ProcedureStep]
    imported_from: str | None = None


class ProcedureFile(Model):
    """A procedure kept in its own YAML or JSON file.

    The file holds what an inline ``Procedure`` would: ``title``,
    ``description``, and ``steps``. Nothing else can be given alongside
    ``path``, so a procedure is defined in one place, not split between
    calkit.yaml and the file it points at. ``calkit.procedures.load``
    resolves one of these to the ``Procedure`` it names.
    """

    model_config = ConfigDict(extra="forbid")
    path: str = Field(
        description=(
            "Path to a YAML or JSON file holding the procedure, relative "
            "to the project root."
        )
    )

    @model_validator(mode="before")
    @classmethod
    def _refuse_inline_fields(cls, data: object) -> object:
        # Said here rather than left to the extra-keys error, since that
        # would read as if the inline keys were simply unknown
        if isinstance(data, dict):
            inline = sorted(set(data) & set(Procedure.model_fields))
            if inline:
                raise ValueError(
                    "A procedure is either a path to a file or written "
                    f"inline, not both (got path with {', '.join(inline)})"
                )
        return data


def _procedure_form(v: object) -> str:
    # Routes on the presence of ``path`` so the error for a bad entry comes
    # from the one model it was meant for, rather than from both
    if isinstance(v, dict):
        return "file" if "path" in v else "inline"
    return "file" if isinstance(v, ProcedureFile) else "inline"


# What an entry under ``procedures`` can be: the procedure itself, or a
# pointer to the file that holds it.
ProcedureEntry = Annotated[
    Annotated[ProcedureFile, Tag("file")]
    | Annotated[Procedure, Tag("inline")],
    Discriminator(_procedure_form),
]


class Release(Model):
    kind: (
        Literal[
            "project",
            "publication",
            "dataset",
            "figure",
            "presentation",
            "software",
            "model",
        ]
        | None
    ) = Field(
        default=None,
        description=(
            "What kind of artifact is being released, e.g., project, "
            "dataset, figure, publication."
        ),
    )
    path: str | list[str] | None = Field(
        default=None,
        description="A list if more than one path was released.",
    )
    title: str | None = Field(
        default=None,
        description=(
            "Title given to the release where it's published, if one was "
            "given. Otherwise it's titled from what's released and its name."
        ),
    )
    git_rev: str | None = Field(
        default=None,
        deprecated=True,
        description=(
            "Deprecated; recorded in .calkit/imports.json instead, with "
            "the other things a fetch resolves to."
        ),
    )
    # Version of Calkit that created the release, for reproducibility.
    calkit_version: str | None = None
    date: str | None = None
    publisher: str | None = None
    record_id: int | str | None = None
    doi: str | None = None
    url: str | None = None
    description: str | None = None
    # Internal releases are frozen, locally-stored snapshots that are not
    # published to an archival service, so they carry no publisher or DOI.
    internal: bool = False
    # Path (relative to the project root) to the renamed, self-describing copy
    # of the artifact kept within the release directory, e.g.
    # ".calkit/releases/v0/my-project-slides-v0.pdf". Only set for internal
    # releases, which store the artifact in the repo rather than ignoring it.
    stored_path: str | None = None
    # Whether the release bundles the pipeline and inputs needed to
    # rebuild its path, rather than just the artifact itself.
    includes_pipeline: bool = False
    # Whether the released file carries its kit.
    includes_kit: bool = False
    # Whether it's only this record so far, drafted for GitHub, to be
    # published once it's merged. An archival service says whether its own
    # drafts are published.
    draft: bool = False
    # Whether one drafted for GitHub becomes the repo's latest release when
    # it's published. Only a project release does unless this says.
    github_latest: bool | None = None


class StaticHtmlApp(Model):
    """An app served as static files, with no backend.

    ``path`` points at the HTML file itself rather than its directory, since
    the kind names a file type. The containing directory is the serving root,
    so sibling assets are served alongside it, and ``index.html`` is implied
    when a directory is served.

    There is no ``url`` field: for apps a hub serves, the URL is derived from
    the project and the app's key, and a value written here could only go
    stale.
    """

    kind: Literal["static-html"] = "static-html"
    path: str
    title: str | None = None
    description: str | None = None
    # The stage that produces this app, mirroring how figures and datasets
    # record their provenance.
    stage: str | None = None
    # Catch typos, and reject a hand-written ``url`` rather than silently
    # ignoring it
    model_config = ConfigDict(extra="forbid")

    @field_validator("path")
    @classmethod
    def check_path_is_a_file_in_the_project(cls, v: str) -> str:
        """The path names the app's HTML entrypoint, not its directory.

        Its parent is what gets served, so a path that isn't a file leaves
        nothing to serve and no root to serve it from.
        """
        if not v.strip():
            raise ValueError("Path must not be empty")
        p = PurePosixPath(v)
        if p.is_absolute():
            raise ValueError(f"Path must be relative: {v}")
        norm = posixpath.normpath(v)
        if norm == "." or norm.startswith(".."):
            raise ValueError(
                f"Path must be a file within the project, not '{v}'"
            )
        if not norm.endswith((".html", ".htm")):
            raise ValueError(
                f"Path must name an HTML file for a static-html app, got '{v}'"
            )
        return norm

    @property
    def serve_dir(self) -> str:
        """The directory to serve, i.e., the app's root."""
        return PurePosixPath(self.path).parent.as_posix()


class ShowcaseFigure(Model):
    figure: str


class ShowcaseText(Model):
    text: str


class ShowcaseMarkdown(Model):
    markdown: str


class ShowcasePublication(Model):
    publication: str


class ShowcaseMarkdownFile(Model):
    markdown_file: str


class ShowcaseYamlFile(Model):
    yaml_file: str
    object_name: str | None = None


class ShowcaseNotebook(Model):
    notebook: str


class ShowcaseApp(Model):
    """Show an app in the project's showcase, by its key in ``apps``."""

    app: str


class Subproject(Model):
    """A smaller project executed as part of this one."""

    path: str = Field(
        description="Path to the subproject directory, relative to this "
        "project's root."
    )
    description: str | None = None


class OverleafSync(Model):
    """Configuration for syncing a directory with an Overleaf project."""

    url: str | None = Field(
        default=None, description="URL of the Overleaf project."
    )
    sync_paths: list[str] | None = Field(
        default=None,
        description="Paths synced in both directions with Overleaf.",
    )
    push_paths: list[str] | None = Field(
        default=None,
        description="Paths only pushed to Overleaf, never pulled back.",
    )


class DerivedFromProject(Model):
    project: str
    git_repo_url: str
    git_rev: str


class ProjectStatus(Model):
    timestamp: datetime
    status: Literal["in-progress", "on-hold", "completed"]
    message: str | None = None


class FigureEvidence(Model):
    """Evidence to back up the answer to a question."""

    kind: Literal["figure"] = "figure"
    path: str
    explanation: str | None = None
    git_ref: str | None = Field(
        default=None,
        description=(
            "Git reference (branch, tag, or commit hash) pointing to the "
            "version of the repository where the figure can be found."
        ),
    )


class ResultsEvidence(Model):
    """Evidence in the form of a results file: a set of values, a table, a
    map, whatever the pipeline wrote.

    ``values`` names related values within it, like the fields of a struct
    or object,
    so each can be templated into the answer as ``value`` evidence would be
    without an entry per value.
    """

    # Null too, since an entry with no kind and a key or values is a result
    kind: Literal["result"] | None = "result"
    path: str
    key: str | None = Field(
        default=None,
        description=(
            "Deprecated: use 'value' evidence for a single value within a "
            "results file."
        ),
    )
    values: dict[str, str] | None = Field(
        default=None,
        description=(
            "Values within the results file, mapping each name, under which "
            "it can be templated into the question's text, to its key. Names "
            "must be unique within the question."
        ),
    )
    explanation: str | None = None
    git_ref: str | None = Field(
        default=None,
        description=(
            "Git reference (branch, tag, or commit hash) pointing to the "
            "version of the repository where the result can be found."
        ),
    )

    @field_validator("kind", mode="after")
    @classmethod
    def _result_kind(cls, kind: str | None) -> str:
        return "result"

    @model_validator(mode="after")
    def _key_or_values(self) -> ResultsEvidence:
        if self.key is not None and self.values is not None:
            raise ValueError("a result takes 'values' or 'key', not both")
        return self


_KEY_DESCRIPTION = (
    "Key of the value within the results file. It is split on dots and "
    "walked into nested objects, taking the longest run of parts that names "
    "a key at each level, with integers indexing lists."
)


class ValueEvidence(Model):
    """Evidence in the form of one value from a results file.

    The value is never copied into ``calkit.yaml``: the pipeline owns it,
    and the entry only points at it. Under its ``name`` it can be templated
    into the question's prose with Python format syntax, e.g.,
    ``"about {improvement:.1f}x"``, so a number in an answer is read from
    the results file when the question is displayed and cannot go stale.
    """

    kind: Literal["value"] = "value"
    path: str
    key: str = Field(description=_KEY_DESCRIPTION)
    name: str | None = Field(
        default=None,
        description=(
            "Name under which the value can be templated into the "
            "question's text, as in '{name:.2f}'. Defaults to the key. Must "
            "be unique within the question."
        ),
    )
    explanation: str | None = None
    git_ref: str | None = Field(
        default=None,
        description=(
            "Git reference (branch, tag, or commit hash) pointing to the "
            "version of the repository where the value can be found."
        ),
    )


class TableEvidence(Model):
    """Evidence in the form of a table."""

    kind: Literal["table"] = "table"
    path: str
    explanation: str | None = None
    git_ref: str | None = Field(
        default=None,
        description=(
            "Git reference (branch, tag, or commit hash) pointing to the "
            "version of the repository where the table can be found."
        ),
    )


class PublicationEvidence(Model):
    """Evidence in the form of a publication.

    The pointer to *where* in the publication the evidence lives is split in
    two, in the spirit of a W3C selector: ``section`` is for the reader, and
    ``label`` is an anchor in the source (e.g., a LaTeX ``\\label``) that
    ``calkit check questions`` can verify still exists, so the reference
    cannot rot when the document is reorganized.
    """

    kind: Literal["publication"] = "publication"
    path: str
    section: str | None = Field(
        default=None,
        description=(
            "Section or subsection of the publication where the evidence "
            "is presented, as a reader would find it, e.g., '4.2' or "
            "'Results'."
        ),
    )
    label: str | None = Field(
        default=None,
        description=(
            "Anchor for the section in the publication's source, e.g., a "
            "LaTeX label such as 'sec:results'. Checked against the "
            "source of the LaTeX stage that builds the publication."
        ),
    )
    explanation: str | None = None
    git_ref: str | None = Field(
        default=None,
        description=(
            "Git reference (branch, tag, or commit hash) pointing to the "
            "version of the repository where the publication can be found."
        ),
    )


class DocumentEvidence(Model):
    """Evidence in the form of a document cited by path, e.g., a Markdown
    write-up, without declaring it as a publication.

    The document must be built by a pipeline stage, usually a Markdown
    stage, so its numbers are injected from the results and go stale with
    them; one written by hand is an error, like a typed-in value.
    """

    kind: Literal["document"] = "document"
    path: str
    section: str | None = Field(
        default=None,
        description=(
            "Section of the document where the evidence is presented, as a "
            "reader would find it, e.g., '4.2' or 'Results'."
        ),
    )
    explanation: str | None = None
    git_ref: str | None = Field(
        default=None,
        description=(
            "Git reference (branch, tag, or commit hash) pointing to the "
            "version of the repository where the document can be found."
        ),
    )


class FileEvidence(Model):
    """Evidence in the form of a file cited as-is by its path, e.g., a log,
    a transcript excerpt, a script, or a raw output, optionally at specific
    lines.

    It has no ``kind``. An entry without one that has a ``key`` or
    ``values`` is a ``result``, which is how those used to be written.
    """

    kind: None = Field(
        default=None,
        description="Left out, or null, for a file cited by its path.",
    )
    path: str
    lines: (
        Annotated[int, Field(ge=1)]
        | Annotated[str, Field(pattern=r"^\s*\d+\s*([-–]\s*\d+\s*)?$")]
        | None
    ) = Field(
        default=None,
        description=(
            "Line or inclusive range of lines in the file where the evidence "
            "is, e.g., 8 or '8-12'. Checked against the file, so a citation "
            "of lines that are no longer there is an error."
        ),
    )
    explanation: str | None = None
    git_ref: str | None = Field(
        default=None,
        description=(
            "Git reference (branch, tag, or commit hash) pointing to the "
            "version of the repository where the file can be found."
        ),
    )

    @field_validator("lines", mode="before")
    @classmethod
    def _lines_format(cls, lines: object) -> object:
        from calkit.questions import parse_lines

        if lines is not None:
            parse_lines(lines)
        return lines


def _evidence_tag(value: object) -> str | None:
    # Resolved as the check resolves it, so the two can't disagree
    from calkit.questions import get_evidence_kind

    if isinstance(value, Model):
        value = value.model_dump()
    if not isinstance(value, dict):
        return None
    return get_evidence_kind(value) or "file"


def _evidence_any_of(schema: dict[str, Any]) -> None:
    """Publish the evidence union as ``anyOf`` rather than ``oneOf``.

    Every kind but a value's has a default or optional ``kind``, so an
    entry with just a path, a file, matches several of them, which ``oneOf``
    would reject.
    """
    for option in schema.get("anyOf") or []:
        items = option.get("items") or {}
        if "oneOf" in items:
            items["anyOf"] = items.pop("oneOf")


Evidence = Annotated[
    Annotated[FigureEvidence, Tag("figure")]
    | Annotated[ResultsEvidence, Tag("result")]
    | Annotated[ValueEvidence, Tag("value")]
    | Annotated[TableEvidence, Tag("table")]
    | Annotated[PublicationEvidence, Tag("publication")]
    | Annotated[DocumentEvidence, Tag("document")]
    | Annotated[FileEvidence, Tag("file")],
    Discriminator(_evidence_tag),
]


class SignOff(Model):
    """A person's sign-off on a question, as a verification or validation.

    It applies to the question as it was at the commit that added it, which
    is read from Git rather than written here, so a sign-off can't quietly
    carry over to something nobody checked.
    """

    model_config = ConfigDict(extra="forbid")
    by: _Person = Field(
        description=(
            "Who signed off. Generative AI tools used are disclosed with "
            "their ``with_ai``."
        )
    )
    date: date_type | datetime = Field(
        description=(
            "When they signed off. Written with the time, so signing off "
            "again, even on the same day, records a new sign-off."
        )
    )
    notes: str | None = Field(
        default=None,
        description="What they checked, or anything they want on record.",
    )


class Question(Model):
    """A question the project hopes to answer.

    Each piece of evidence defines what it points at inline, discriminated by
    ``kind``, so citing something doesn't require declaring it at the top
    level first. The top-level collections are for the things worth naming or
    annotating, not a registry that evidence has to be registered in.

    Keep the answer to the claim itself and let the evidence carry the
    numbers: a ``value`` evidence entry can be templated into the text by
    name, as in ``"about {improvement:.1f}x"``, so it is read from the
    results file rather than retyped. Longer reasoning belongs in the
    publication, pointed at with a publication evidence entry and its
    ``section``.

    An answer is a claim about the evidence as it was when the answer was
    last edited, and Git records when that was. ``calkit check questions``
    reports evidence that has changed since that commit. People sign off on
    a question in two ways. A verification says the stages behind the
    evidence implement the ``approach``, and goes stale when the approach or
    those stages change. A validation says the approach suits the question
    and the evidence justifies the answer, and goes stale when the question
    or its evidence changes.
    """

    name: str | None = Field(
        default=None,
        description=(
            "Name for the question, e.g., for quoting its answer in a "
            "document through 'calkit latex from-questions'. Unlike its "
            "position in the list, it survives questions being added or "
            "reordered. Must be unique among the project's questions."
        ),
    )
    question: str
    hypothesis: str | None = None
    approach: str | None = Field(
        default=None,
        description=(
            "One sentence on how the question is answered, e.g., the method "
            "the pipeline implements. The stages themselves aren't listed "
            "here, since they follow from the evidence the pipeline produces."
        ),
    )
    answer: str | dict[str, str] | None = Field(
        default=None,
        description=(
            "The claim the evidence supports. A mapping keyed by 'if "
            "<condition>', 'elif <condition>' and 'else' picks its wording "
            "from the evidence, so an answer resting on a threshold states "
            "the other outcome instead of going stale when a value moves."
        ),
    )
    notes: str | None = Field(
        default=None,
        description=(
            "Free-form notes, e.g., why a question is still open and what "
            "would answer it. Unlike an answer, notes make no claim, so a "
            "question with notes and no answer is reported as unanswered "
            "rather than as an answer lacking evidence."
        ),
    )
    evidence: list[Evidence] | None = Field(
        default=None, json_schema_extra=_evidence_any_of
    )
    verifications: list[SignOff] | None = Field(
        default=None,
        description=(
            "Sign-offs that the pipeline stages behind the evidence implement "
            "the approach correctly, i.e., the answer was worked out right. "
            "Stale once the approach or any of those stages changes. One per "
            "person; signing off again replaces theirs."
        ),
    )
    validations: list[SignOff] | None = Field(
        default=None,
        description=(
            "Sign-offs that the approach suits the question and the evidence "
            "justifies the answer, i.e., the right thing was worked out. "
            "Stale once the question, hypothesis, approach, answer, or "
            "evidence changes. One per person; signing off again replaces "
            "theirs."
        ),
    )

    @field_validator("name")
    @classmethod
    def check_name_not_a_position(cls, v: str | None) -> str | None:
        # A question is also addressable by its position, so an all-digit
        # name would be ambiguous with some other question's number
        if v is not None and v.isdigit():
            raise ValueError(
                f"Question name {v!r} can't be a number, since questions "
                "are also addressed by position"
            )
        return v


class GoogleDocsSync(Model):
    """A Markdown file kept the same as a Google Docs document, so it can be
    edited in either place.
    """

    # Always given, so what else can be synced, e.g., only a document's
    # figures, can be told apart
    kind: Literal["google-docs"]
    path: str = Field(description="Path to the Markdown file.")
    url: str = Field(description="URL of the Google Docs document.")
    comments: bool = Field(
        default=True,
        description="Whether to keep the document's comments in the file.",
    )

    @field_validator("path")
    @classmethod
    def check_path(cls, v: str) -> str:
        path = posixpath.normpath(v)
        if posixpath.isabs(path) or path.split("/")[0] == "..":
            raise ValueError("Must be in the project")
        if not path.lower().endswith(".md"):
            raise ValueError("Must be a Markdown file")
        return path

    @field_validator("url")
    @classmethod
    def check_url(cls, v: str) -> str:
        from calkit.google import get_file_kind

        if get_file_kind(v) != "document":
            raise ValueError(f"Not a Google Docs URL: {v}")
        return v if "://" in v else f"https://{v}"


class ProjectInfo(Model):
    """All of the project's information or metadata, written to the
    ``calkit.yaml`` file.

    This model is the source of truth for the published JSON schema, so every
    key that can validly appear in ``calkit.yaml`` should be declared here.
    Unknown keys are tolerated rather than rejected while the schema evolves;
    the pipeline is where typos are caught.
    """

    # Extra keys are allowed while the schema is still evolving, so a
    # project using a newer or experimental feature (e.g. ``app``, ``ops``)
    # isn't reported as invalid. The pipeline stays strict, since that's
    # where a typo'd key silently changes what runs.
    model_config = ConfigDict(populate_by_name=True)
    schema_: str | None = Field(
        default=None,
        alias="$schema",
        description="URL of the JSON schema describing this file.",
    )
    title: str | None = Field(
        default=None, description="A human-readable title for the project."
    )
    owner: str | None = Field(
        default=None,
        description="The account name that owns the project on Calkit.",
    )
    description: str | None = Field(
        default=None, description="A short description of the project."
    )
    name: str | None = Field(
        default=None,
        description="The project's name on Calkit, e.g., 'my-project'.",
    )
    hub: str | None = Field(
        default=None,
        description="Base URL of the Calkit Hub on which the project is "
        "shared, backed up, and collaborated on, e.g., 'calkit.io'. The "
        "scheme can be omitted, in which case https is inferred, or http "
        "for a local host. Each project belongs to at most one hub, which "
        "makes 'ck://' paths resolvable against a known instance. Projects "
        "with no hub set are assumed to belong to 'calkit.io'.",
    )
    git_repo_url: str | None = Field(
        default=None, description="URL of the project's Git repository."
    )
    show_provenance: bool = Field(
        default=True,
        description=(
            "Show where each figure, table, file, and value a Quarto or MyST "
            "document shows from the project came from, collapsed under it. "
            "Each can turn it off for itself with 'provenance=false'."
        ),
    )
    derived_from: DerivedFromProject | None = Field(
        default=None,
        description="The project this one was created as a copy of.",
    )
    questions: list[str | Question] = Field(
        default=[], description="Questions the project seeks to answer."
    )
    requirements: list[RequirementType] = Field(
        default=[],
        description=(
            "What must be true of the machine before the project runs: "
            "applications that must be on PATH, environmental variables, "
            "per-machine setup steps, and constraints on machine properties "
            "like CPU count. These describe the host, which is the built-in "
            "'_system' environment; a 'system' environment declares its own."
        ),
    )
    dependencies: list[RequirementType] = Field(
        default=[],
        description=(
            "Deprecated alias for 'requirements', still honored so existing "
            "projects keep working. Set one or the other, not both."
        ),
    )
    parameters: ParametersType | None = Field(
        default=None,
        description="Project-level parameters, which can be referenced from "
        "pipeline stages.",
    )
    pipeline: Pipeline | None = Field(
        default=None, description="The project's reproducible pipeline."
    )
    # A plain list: Dataset itself carries ``imported_from``, so a malformed
    # one is an error here rather than a key quietly dropped, which is what
    # a union with a looser fallback would have done.
    datasets: list[Dataset] = Field(
        default=[], description="The project's datasets."
    )
    figures: list[Figure] = Field(
        default=[], description="The project's figures."
    )
    results: list[Result] = Field(
        default=[],
        description="The project's findings, each referring to a file, or to "
        "part of one.",
    )
    documents: list[Document] = Field(
        default=[],
        description="The project's documents not yet labeled a publication "
        "or presentation.",
    )
    publications: list[Publication] = Field(
        default=[],
        description="The project's papers, reports, and proposals.",
    )
    presentations: list[Presentation] = Field(
        default=[], description="The project's slides and posters."
    )
    tables: list[Table] = Field(
        default=[],
        description="The project's tables. Only needed for tables worth a "
        "title of their own; evidence can point at one inline.",
    )
    references: list[ReferenceCollection] = Field(
        default=[], description="The project's bibliographies."
    )
    environments: dict[
        str,
        # Discriminated on ``kind``, like pipeline stages, for two reasons.
        # The union is closed, so an environment matching no kind-specific
        # class is reported rather than silently validating with its fields
        # dropped; without the discriminator that only holds when ``kind`` is
        # present, since a kind-less environment would fall through to
        # whichever class happens to fit. It also decides what to report
        # against, so a uv-venv missing ``path`` is told exactly that instead
        # of "is not valid under any of the given schemas".
        Annotated[
            CondaEnvironment
            | DockerEnvironment
            | JuliaEnvironment
            | MatlabEnvironment
            | MatlabDockerEnvironment
            | OctaveEnvironment
            | PixiEnvironment
            | REnvironment
            | SlurmEnvironment
            | PBSEnvironment
            | VenvEnvironment
            | UvEnvironment
            | UvVenvEnvironment
            | NpmEnvironment
            | BunEnvironment
            | NixEnvironment
            | TexLiveEnvironment
            | SystemEnvironment
            | SwitchEnvironment,
            Discriminator("kind"),
        ],
    ] = Field(
        default={},
        description="Environments in which pipeline stages are run, keyed by "
        "name.",
    )
    misc: list[MiscArtifact] = Field(
        default=[],
        description=(
            "Paths worth attributing that aren't one of the typed "
            "artifacts, e.g. an image someone sent over or a file produced "
            "with help from a generative AI tool."
        ),
    )
    software: list[Software] = Field(
        default=[], description="Software created as part of the project."
    )
    notebooks: list[Notebook] = Field(
        default=[], description="The project's Jupyter notebooks."
    )
    procedures: dict[str, ProcedureEntry] = Field(
        default={},
        description="Procedures, typically executed by a human, keyed by "
        "name. Each is written inline or points at the file holding it.",
    )
    releases: dict[str, Release] = Field(
        default={},
        description="Published or archived snapshots, keyed by name.",
    )
    # Keyed by slug rather than a list, since the key becomes a public URL
    # segment and must stay stable if the app's path is renamed. Keying also
    # makes a duplicate slug a parse error rather than a validation pass.
    apps: dict[str, StaticHtmlApp] = Field(
        default={},
        description="The project's apps, keyed by name.",
    )
    showcase: (
        list[
            ShowcaseFigure
            | ShowcaseText
            | ShowcaseMarkdown
            | ShowcaseMarkdownFile
            | ShowcaseYamlFile
            | ShowcaseNotebook
            | ShowcasePublication
            | ShowcaseApp
        ]
        | None
    ) = Field(
        default=None,
        description="Elements that best represent the project, shown on its "
        "project homepage on Calkit.",
    )
    subprojects: list[Subproject] = Field(
        default=[],
        description="Smaller projects executed as part of this one.",
    )
    calculations: dict[str, CalculationType] = Field(
        default={},
        description="Calculations that can be run with 'calkit calc run'.",
    )
    env_vars: dict[str, str] = Field(
        default={},
        description="Environmental variables set when running project "
        "commands.",
    )
    syncs: list[GoogleDocsSync] = Field(
        default=[],
        description="Files that can also be edited somewhere else, which "
        "'calkit sync' keeps the same in both places.",
    )
    overleaf_sync: dict[str, OverleafSync] = Field(
        default={},
        description="Overleaf sync configuration, keyed by the path of the "
        "synced directory.",
    )

    @field_validator("syncs")
    @classmethod
    def check_sync_paths_unique(
        cls, v: list[GoogleDocsSync]
    ) -> list[GoogleDocsSync]:
        from calkit.google import get_file_id

        for what, values in [
            ("Paths", [s.path for s in v]),
            ("Documents", [get_file_id(s.url) for s in v]),
        ]:
            dupes = sorted({x for x in values if values.count(x) > 1})
            if dupes:
                raise ValueError(f"{what} can only be synced once: {dupes}")
        return v

    @field_validator("questions")
    @classmethod
    def check_question_names_unique(
        cls, v: list[str | Question]
    ) -> list[str | Question]:
        names = [q.name for q in v if isinstance(q, Question) and q.name]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"Question names must be unique: {dupes}")
        return v

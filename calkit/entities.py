"""A project's named entities, e.g., figures, tables, and values, which
documents and links can refer to by name rather than by path.

Names are declared in calkit.yaml's sections, e.g., a figure's ``name``, or
on a stage's outputs, and each is unique among its kind in the project, as
each output path is unique in the pipeline. An entity without a name is
still reached by its path.

A name has no ``/`` or ``.``, so an argument with either is a path and one
without is a name, which keeps both kinds of reference unambiguous.
"""

import posixpath
import re
from dataclasses import dataclass, replace

# Without / or ., so a document's argument is a name or a path on its face
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

# calkit.yaml's sections whose entries name an entity of a kind
SECTION_KINDS = {
    "figures": "figure",
    "tables": "table",
    "datasets": "dataset",
    "publications": "publication",
    "presentations": "presentation",
    "documents": "document",
}


@dataclass(frozen=True)
class Entity:
    """Something in a project with a kind and a name."""

    kind: str
    name: str
    # Relative to the project
    path: str
    # Where a value is in its file, e.g., fit.slope
    key: str | None = None
    # Where it's declared, e.g., figures or pipeline.stages.plot.outputs
    declared_in: str = ""
    title: str | None = None
    description: str | None = None


def get_entities(ck_info: dict) -> dict[str, dict[str, Entity]]:
    """A project's named entities by kind and name, from calkit.yaml's
    sections and its stages' outputs.

    A result is declared on purpose, in ``results`` or as a stage output
    of ``kind: result``, and with a key it's the part of its file at that
    key, so one file can hold several. Values are keys into a file, named
    on its stage's output, and naming them doesn't make the file a
    result. Results and values share names, since a document's
    ``ckvalue`` looks in both. Two entities with one name, unless they're the same thing
    declared twice, e.g., a figure a stage outputs and the figures section
    gives a title, is an error, since a reference to it would be ambiguous,
    and so is one thing with two names. A name in ``results`` that
    couldn't be one, which was allowed before names were checked, is left
    out rather than stopping the project, and still read as a result's
    name where it was before.
    """
    out: dict[str, dict[str, Entity]] = {}

    def add(entity: Entity) -> None:
        if not NAME_RE.match(entity.name):
            if entity.declared_in == "results":
                return
            raise ValueError(
                f"'{entity.name}' in {entity.declared_in} can't be a name; "
                "use letters, numbers, - and _, without / or ."
            )
        names = out.setdefault(entity.kind, {})
        # A value and a result can't share a name either
        shared = {"value": "result", "result": "value"}.get(entity.kind)
        other = out.get(shared, {}).get(entity.name) if shared else None
        if other is not None:
            raise ValueError(
                f"'{entity.name}' names both a {other.kind}, in "
                f"{other.declared_in}, and a {entity.kind}, in "
                f"{entity.declared_in}; names must be unique to refer to one"
            )
        renamed = next(
            (
                e
                for e in names.values()
                if (e.path, e.key) == (entity.path, entity.key)
                and e.name != entity.name
            ),
            None,
        )
        if renamed is not None:
            what = entity.path + (f" at {entity.key}" if entity.key else "")
            raise ValueError(
                f"{what} is named both '{renamed.name}', in "
                f"{renamed.declared_in}, and '{entity.name}', in "
                f"{entity.declared_in}; give it one name"
            )
        existing = names.get(entity.name)
        if existing is not None and (existing.path, existing.key) != (
            entity.path,
            entity.key,
        ):
            raise ValueError(
                f"Two {entity.kind}s are named '{entity.name}', in "
                f"{existing.declared_in} and {entity.declared_in}; names "
                "must be unique among their kind"
            )
        if existing is None:
            names[entity.name] = entity
        elif entity.title or entity.description:
            # Declared in both places, a title from either is kept
            names[entity.name] = replace(
                existing,
                title=existing.title or entity.title,
                description=existing.description or entity.description,
            )

    def norm(path: object, wdir: object = None) -> str | None:
        if not isinstance(path, str) or not path:
            return None
        wdir = wdir if isinstance(wdir, str) else ""
        return posixpath.normpath(posixpath.join(wdir, path))

    def as_list(value) -> list:
        # A hand-written calkit.yaml can give anything, e.g., results: 5
        return value if isinstance(value, list) else []

    results = [
        r
        for r in as_list(ck_info.get("results"))
        if isinstance(r, dict) and isinstance(r.get("name"), (str, type(None)))
    ]
    # A name results gives more than once was a result's before names were
    # checked, e.g., one file with keys given in each entry, so it's left
    # to be read that way
    result_names = [str(r.get("name")) for r in results if r.get("name")]
    legacy = {n for n in result_names if result_names.count(n) > 1}

    for section, kind in SECTION_KINDS.items():
        for entry in as_list(ck_info.get(section)):
            if not isinstance(entry, dict) or not isinstance(
                entry.get("name"), str
            ):
                continue
            path = norm(entry.get("path"))
            if path is not None:
                add(
                    Entity(
                        kind,
                        str(entry["name"]),
                        path,
                        None,
                        section,
                        entry.get("title"),
                        entry.get("description"),
                    )
                )
    for entry in results:
        if not entry.get("name") or str(entry["name"]) in legacy:
            continue
        path = norm(entry.get("path"))
        if path is None:
            continue
        key = entry.get("key")
        add(
            Entity(
                "result",
                str(entry["name"]),
                path,
                str(key) if key else None,
                "results",
                entry.get("title"),
                entry.get("description"),
            )
        )
    pipeline = ck_info.get("pipeline")
    stages = pipeline.get("stages") if isinstance(pipeline, dict) else None
    for stage_name, stage in (
        stages.items() if isinstance(stages, dict) else []
    ):
        if not isinstance(stage, dict):
            continue
        where = f"pipeline.stages.{stage_name}.outputs"
        for output in as_list(stage.get("outputs")):
            if not isinstance(output, dict):
                continue
            path = norm(output.get("path"), stage.get("wdir"))
            if path is None:
                continue
            output_kind = output.get("kind")
            if output.get("name") and output_kind:
                add(
                    Entity(
                        str(output_kind),
                        str(output["name"]),
                        path,
                        None,
                        where,
                        output.get("title"),
                        output.get("description"),
                    )
                )
            for value in as_list(output.get("values")):
                if (
                    isinstance(value, dict)
                    and value.get("name")
                    and value.get("key")
                ):
                    add(
                        Entity(
                            "value",
                            str(value["name"]),
                            path,
                            str(value["key"]),
                            where,
                        )
                    )
    return out


def get_value(
    entities: dict[str, dict[str, Entity]], name: str
) -> Entity | None:
    """The value a document shows by a name alone: a named value, or else a
    result with a key, which is the part of its file at that key.
    """
    value = entities.get("value", {}).get(name)
    if value is not None:
        return value
    result = entities.get("result", {}).get(name)
    return result if result is not None and result.key else None


def get_path(ck_info: dict, kind: str, name: str) -> str | None:
    """The path of the entity of a kind a name declares, if any."""
    entity = get_entities(ck_info).get(kind, {}).get(name)
    return entity.path if entity is not None else None


def get_by_path(ck_info: dict, kind: str) -> dict[str, Entity]:
    """A kind's named entities by their paths, or none where calkit.yaml
    names two things alike, which listing shouldn't stop on.
    """
    try:
        entities = get_entities(ck_info).get(kind, {})
    except ValueError:
        return {}
    return {e.path: e for e in entities.values()}


def resolve_path(ck_info: dict, kind: str, ref: str) -> str:
    """The path a reference to an entity of a kind means: the named one's,
    or else the reference itself, as a path.
    """
    if not NAME_RE.match(ref):
        return ref
    return get_path(ck_info, kind, ref) or ref

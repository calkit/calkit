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

    A result with a key names a value, and one without names the file.
    Two entities of a kind with one name, unless they're the same thing
    declared twice, e.g., a figure a stage outputs and the figures section
    gives a title, is an error, since a reference to it would be ambiguous.
    """
    out: dict[str, dict[str, Entity]] = {}

    def add(entity: Entity) -> None:
        if not NAME_RE.match(entity.name):
            raise ValueError(
                f"'{entity.name}' in {entity.declared_in} can't be a name; "
                "use letters, numbers, - and _, without / or ."
            )
        names = out.setdefault(entity.kind, {})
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

    def norm(path: object, wdir: str | None = None) -> str | None:
        if not isinstance(path, str) or not path:
            return None
        return posixpath.normpath(posixpath.join(wdir or "", path))

    for section, kind in SECTION_KINDS.items():
        for entry in ck_info.get(section) or []:
            if not isinstance(entry, dict) or not entry.get("name"):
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
    for entry in ck_info.get("results") or []:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        path = norm(entry.get("path"))
        if path is None:
            continue
        key = entry.get("key")
        add(
            Entity(
                "value" if key else "result",
                str(entry["name"]),
                path,
                str(key) if key else None,
                "results",
                entry.get("title"),
                entry.get("description"),
            )
        )
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for stage_name, stage in (
        stages.items() if isinstance(stages, dict) else []
    ):
        if not isinstance(stage, dict):
            continue
        where = f"pipeline.stages.{stage_name}.outputs"
        for output in stage.get("outputs") or []:
            if not isinstance(output, dict):
                continue
            path = norm(output.get("path"), stage.get("wdir"))
            if path is None:
                continue
            # One naming values is a result, which needn't say so
            kind = output.get("kind") or (
                "result" if output.get("values") else None
            )
            if output.get("name") and kind:
                add(
                    Entity(
                        str(kind),
                        str(output["name"]),
                        path,
                        None,
                        where,
                        output.get("title"),
                        output.get("description"),
                    )
                )
            for value in output.get("values") or []:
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


def get_value(ck_info: dict, name: str) -> Entity | None:
    """The value a name declares, if any."""
    return get_entities(ck_info).get("value", {}).get(name)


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

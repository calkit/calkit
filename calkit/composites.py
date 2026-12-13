"""Composites, i.e., project files that show figures, values, and tables
linked from the project, e.g., a PowerPoint deck or a LaTeX document that
loads calkit.sty, and the components each shows.
"""

from __future__ import annotations

import os
import posixpath
from dataclasses import dataclass, field

# Formats composites are read from, by file extension
FORMATS = {
    ".pptx": "powerpoint",
    ".pptm": "powerpoint",
    ".tex": "latex",
    ".qmd": "quarto",
    ".md": "markdown",
}
# Stage kinds that build or export a composite from the path they name
SOURCE_STAGE_KINDS = {
    "pptx-export": "source_path",
    "latex": "target_path",
    "quarto": "target_path",
}


@dataclass(frozen=True)
class Component:
    """A figure, value, table, or included file a composite shows."""

    kind: str
    path: str
    key: str | None = None
    format: str | None = None


@dataclass
class Composite:
    """A file that shows components, and the stage that builds or exports
    it, if any.
    """

    path: str
    format: str
    components: list[Component] = field(default_factory=list)
    stage: str | None = None
    outputs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "format": self.format,
            "components": len(self.components),
            "stage": self.stage,
            "outputs": self.outputs,
        }


def get_format(path: str, myst_documents: set[str] | None = None) -> str:
    """The format a composite at ``path`` is read as, raising
    ``ValueError`` for one that can't be.

    Markdown is MyST's if a ``myst`` stage builds it, else Quarto's.
    """
    ext = os.path.splitext(path)[1].lower()
    fmt = FORMATS.get(ext)
    if fmt is None:
        raise ValueError(
            f"{path} isn't a PowerPoint, LaTeX, Quarto, or MyST file"
        )
    if fmt == "markdown":
        return "myst" if path in (myst_documents or set()) else "quarto"
    return fmt


def get_components(
    path: str, wdir: str = ".", ck_info: dict | None = None
) -> list[Component]:
    """The components the composite at ``path``, relative to ``wdir``,
    shows, in order and each once.

    Raises ``FileNotFoundError`` for a missing file and ``ValueError`` for
    one of a format components aren't read from.
    """
    import calkit

    path = posixpath.normpath(path.replace("\\", "/"))
    full_path = os.path.join(wdir, path)
    if not os.path.isfile(full_path):
        raise FileNotFoundError(f"{path} doesn't exist")
    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    fmt = get_format(path, _get_myst_documents(ck_info, wdir))
    if fmt == "powerpoint":
        components = _get_deck_components(path, wdir)
    elif fmt == "latex":
        components = _get_latex_components(full_path, wdir)
    else:
        components = _get_markdown_components(path, fmt, wdir, ck_info)
    return list(dict.fromkeys(components))


def _get_deck_components(path: str, wdir: str) -> list[Component]:
    import calkit.pptx

    return [
        Component(kind=c.kind, path=c.path, key=c.key, format=c.format)
        for c in calkit.pptx.get_linked_components(path, wdir)
    ]


def _get_latex_components(full_path: str, wdir: str) -> list[Component]:
    import calkit.latex

    _, found = calkit.latex.read_ck_usage(full_path)
    components = []
    for c in found:
        rel, _ = calkit.latex.component_path(
            c, lambda p: os.path.isfile(os.path.join(wdir, p))
        )
        components.append(
            Component(
                kind=c.kind,
                path=rel or c.path,
                key=c.key,
                format=c.format or None,
            )
        )
    return components


def _get_markdown_components(
    path: str, fmt: str, wdir: str, ck_info: dict
) -> list[Component]:
    import calkit.markdown
    import calkit.myst
    import calkit.quarto

    text = calkit.quarto.read_document_text(os.path.join(wdir, path))
    if text is None:
        return []
    results = calkit.markdown.results_by_name(ck_info)
    if fmt == "myst":
        files, roles, _ = calkit.myst.extract_document(
            text,
            path,
            read_text=lambda p: calkit.quarto.read_document_text(
                os.path.join(wdir, p)
            ),
            results=results,
        )
        values = [v for _, _, v in roles]
    else:
        files = (
            calkit.quarto.extract_components(text)
            if calkit.quarto.has_components(text)
            else []
        )
        values = calkit.quarto.extract_values(text, path, results=results)
    # In the order they're shown, with what an included file shows after
    found = [
        ((f.document or path) != path, f.line, Component(f.kind, f.path))
        for f in files
    ] + [
        (False, v.line, Component("value", v.path, v.key, v.format))
        for v in values
    ]
    return [c for _, _, c in sorted(found, key=lambda x: (x[0], x[1]))]


def _get_myst_documents(ck_info: dict, wdir: str) -> set[str]:
    return {
        doc
        for docs in _get_myst_stage_documents(ck_info, wdir).values()
        for doc in docs
    }


def _get_myst_stage_documents(ck_info: dict, wdir: str) -> dict[str, list]:
    import calkit.myst

    out = {}
    for name, stage in _get_stages(ck_info).items():
        if stage.get("kind") != "myst" or not isinstance(
            stage.get("target_path"), str
        ):
            continue
        target = posixpath.normpath(
            posixpath.join(stage.get("wdir") or "", stage["target_path"])
        )
        if os.path.isfile(os.path.join(wdir, target)) and not (
            target.endswith((".yml", ".yaml"))
        ):
            out[name] = [target]
            continue
        myst_dir = (
            posixpath.dirname(target)
            if target.endswith((".yml", ".yaml"))
            else target
        )
        try:
            out[name] = calkit.myst.find_documents(myst_dir or ".", wdir=wdir)
        except Exception:
            out[name] = []
    return out


def _get_stages(ck_info: dict) -> dict[str, dict]:
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    if not isinstance(stages, dict):
        return {}
    return {k: v for k, v in stages.items() if isinstance(v, dict)}


def get_source_stages(ck_info: dict, wdir: str = ".") -> dict[str, str]:
    """The stage that builds or exports each composite, keyed by its
    path, e.g., a ``pptx-export`` stage's deck.
    """
    out = {}
    for name, stage in _get_stages(ck_info).items():
        key = SOURCE_STAGE_KINDS.get(stage.get("kind"))
        if key is None or not isinstance(stage.get(key), str):
            continue
        path = posixpath.normpath(
            posixpath.join(stage.get("wdir") or "", stage[key])
        )
        out.setdefault(path, name)
    for name, docs in _get_myst_stage_documents(ck_info, wdir).items():
        for doc in docs:
            out.setdefault(doc, name)
    return out


def _get_stage_outputs(wdir: str) -> dict[str, list[str]]:
    import calkit
    import calkit.pipeline

    def read_yaml(name: str) -> dict:
        fpath = os.path.join(wdir, name)
        if not os.path.isfile(fpath):
            return {}
        with open(fpath) as f:
            return calkit.ryaml.load(f) or {}

    dvc_yaml = read_yaml("dvc.yaml")
    dvc_lock = {
        "stages": calkit.pipeline.get_live_lock_stages(
            read_yaml("dvc.lock").get("stages") or {},
            dvc_yaml.get("stages") or {},
        )
    }
    return {
        name: outs
        for name, (_, outs) in calkit.pipeline.get_stage_inputs_and_outputs(
            dvc_yaml, dvc_lock
        ).items()
    }


def list_composites(
    wdir: str = ".", ck_info: dict | None = None
) -> list[Composite]:
    """The project's composites, i.e., the files it keeps that show at
    least one component, and those a stage builds or exports.

    Decks are those kept in Git or DVC or listed in ``calkit.yaml``;
    documents are those a LaTeX, Quarto, or MyST stage builds.
    """
    import calkit
    import calkit.connections

    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    source_stages = get_source_stages(ck_info, wdir)
    listed = [
        posixpath.normpath(entry["path"])
        for kind in ("presentations", "figures", "misc")
        for entry in ck_info.get(kind) or []
        if isinstance(entry, dict)
        and isinstance(entry.get("path"), str)
        and entry["path"].lower().endswith(calkit.connections.DECK_EXTENSIONS)
    ]
    # A subproject's composites are its own
    subprojects = [
        posixpath.normpath(entry["path"]).rstrip("/") + "/"
        for entry in ck_info.get("subprojects") or []
        if isinstance(entry, dict) and isinstance(entry.get("path"), str)
    ]
    candidates = list(
        dict.fromkeys(
            list(source_stages)
            + listed
            + calkit.connections.get_tracked_decks(wdir)
        )
    )
    stage_outputs = None
    composites = []
    for path in candidates:
        if any(path.startswith(sub) for sub in subprojects):
            continue
        try:
            components = get_components(path, wdir, ck_info=ck_info)
        except (FileNotFoundError, ValueError):
            continue
        stage = source_stages.get(path)
        if not components and stage is None:
            continue
        if stage is not None and stage_outputs is None:
            stage_outputs = _get_stage_outputs(wdir)
        composites.append(
            Composite(
                path=path,
                format=get_format(path, _get_myst_documents(ck_info, wdir)),
                components=components,
                stage=stage,
                outputs=(stage_outputs or {}).get(stage, []) if stage else [],
            )
        )
    return sorted(composites, key=lambda c: c.path)


def describe_composite(
    path: str, wdir: str = ".", ck_info: dict | None = None
) -> dict:
    """A composite, the stage that builds or exports it, what that makes,
    and its components, each with the stage that makes it, whether that's
    up to date, any provenance gap, and, for one exported from another
    composite, that composite, described the same way.
    """
    import calkit
    import calkit.pipeline
    import calkit.provenance

    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    path = posixpath.normpath(path.replace("\\", "/"))
    source_stages = get_source_stages(ck_info, wdir)
    stage_sources = {stage: src for src, stage in source_stages.items()}
    stage_outputs = _get_stage_outputs(wdir)
    output_stages = {
        out: name for name, outs in stage_outputs.items() for out in outs
    }

    def get_stage(p: str) -> str | None:
        return calkit.pipeline.get_stage_for_output(
            p, ck_info
        ) or output_stages.get(p)

    def collect(p: str, seen: tuple[str, ...]) -> dict:
        components = get_components(p, wdir, ck_info=ck_info)
        stage = source_stages.get(p)
        node = {
            "path": p,
            "format": get_format(p, _get_myst_documents(ck_info, wdir)),
            "stage": stage,
            "outputs": stage_outputs.get(stage, []) if stage else [],
            "components": [],
        }
        for c in components:
            c_stage = get_stage(c.path)
            item = {
                "kind": c.kind,
                "path": c.path,
                "key": c.key,
                "format": c.format,
                "stage": c_stage,
            }
            source = stage_sources.get(c_stage) if c_stage else None
            if source is not None and source not in seen:
                try:
                    item["composite"] = collect(source, seen + (source,))
                except (FileNotFoundError, ValueError):
                    pass
            node["components"].append(item)
        return node

    tree = collect(path, (path,))
    nodes = [tree]
    items = []
    while nodes:
        node = nodes.pop()
        items += node["components"]
        nodes += [
            i["composite"] for i in node["components"] if "composite" in i
        ]
    stages = sorted(
        {s for s in [tree["stage"]] + [i["stage"] for i in items] if s}
    )
    stale = None
    if stages:
        status = calkit.pipeline.get_status(
            ck_info=ck_info, targets=stages, wdir=wdir
        )
        if status.errors:
            raise RuntimeError("; ".join(status.errors))
        stale = {n.split("@")[0] for n in status.stale_stage_names}
    gaps: dict[str, list[str]] = {}
    for gap in calkit.provenance.find_project_provenance_gaps(
        list(dict.fromkeys(i["path"] for i in items)),
        wdir=wdir,
        ck_info=ck_info,
    ):
        gaps.setdefault(gap.steps[0].path, []).append(str(gap))

    def finish(node: dict) -> None:
        node["up_to_date"] = (
            None
            if node["stage"] is None or stale is None
            else node["stage"] not in stale
        )
        for item in node["components"]:
            item["up_to_date"] = (
                None
                if item["stage"] is None or stale is None
                else item["stage"] not in stale
            )
            item["provenance_gaps"] = gaps.get(item["path"], [])
            if "composite" in item:
                finish(item["composite"])

    finish(tree)
    return tree

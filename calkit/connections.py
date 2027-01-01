"""A project's components and the connections between them: the scripts,
notebooks, and documents in its pipeline, what each makes and shows, and
what's shown with no recorded origin.
"""

from __future__ import annotations

import os
import posixpath
from typing import Any

DOCUMENT_STAGE_KINDS = (
    "latex",
    "quarto",
    "myst",
    "typst",
    "markdown",
    "markdown-pdf",
    "word-to-pdf",
)
# The app a stage's source is edited in, for stage kinds that have one
STAGE_KIND_SYSTEMS = {
    "pptx-export": "powerpoint",
    "inkscape-export": "inkscape",
    "gimp-export": "gimp",
    "word-to-pdf": "word",
    "google-slides-export": "google-slides",
    "google-drawings-export": "google-drawings",
    "google-docs-export": "google-docs",
    "google-sheets-export": "google-sheets",
}
# calkit.yaml's lists whose entries say what kind of thing a path is
ARTIFACT_LIST_KINDS = {
    "figures": "figure",
    "tables": "table",
    "datasets": "dataset",
    "publications": "publication",
    "presentations": "presentation",
}


# Files a PowerPoint deck is kept in
DECK_EXTENSIONS = (".pptx", ".pptm")
# Environment kinds that run stages on another machine
REMOTE_ENVIRONMENT_KINDS = ("slurm", "pbs", "htcondor")
# What saves everything, to every place a project keeps things
SAVE_COMMAND = "calkit save -am '<message>'"


def get_component_kind(stage_kind: str) -> str:
    """What kind of component a pipeline stage of some kind is."""
    if stage_kind in DOCUMENT_STAGE_KINDS:
        return "document"
    if "notebook" in stage_kind:
        return "notebook"
    if stage_kind.endswith("-script"):
        return "script"
    if stage_kind.endswith("-export"):
        return "export"
    if stage_kind == "manual-step":
        return "manual-step"
    return "command"


def get_graph(
    ck_info: dict,
    stage_paths: dict[str, tuple[list[str], list[str]]],
    shown: dict[str, list[dict]],
    gap_paths: set[str],
    typed_numbers: dict[str, list[dict]] | None = None,
    git_url: str | None = None,
    dvc_remotes: dict[str, str] | None = None,
    overleaf_statuses: dict[str, dict] | None = None,
    hub_url: str | None = None,
    answers: list[str | None] | None = None,
    decks: dict[str, list[dict]] | None = None,
) -> dict[str, list[dict]]:
    """A project's components, their parts, and the connections between
    them, as ``nodes`` and ``edges``, with the ``environments`` components
    run in, and the external ``systems`` the project is kept in.

    A system with the ``copy`` role holds copies of some components, kept
    in sync, e.g., an Overleaf project holding a document and what it
    shows, with how many files are waiting to be pushed there. One with
    the ``storage`` role is where the project's files or environments go
    when saved: the hub at ``hub_url``, the Git repo and any DVC remotes,
    given by name with their URLs, that aren't the hub's, each reached
    ``via`` the hub, and Docker registries. Each lists the ``commands``
    that send things there, starting with the one that does all of them.

    The project's ``questions`` say why it exists, each with the ids of
    the nodes its evidence is, and its answer as ``answers`` words it, in
    the order calkit.yaml lists them, with its values filled in.

    Each node has a ``role``:

    - ``component``: a pipeline stage, named for what someone edits, e.g.,
      a script, notebook, or document, with the ``system`` it's edited in
      when that's another app, e.g., ``inkscape``, or a PowerPoint deck no
      stage exports, which has no ``stage``.
    - ``output``: something its ``parent`` component makes.
    - ``input``: something its ``parent`` document shows, e.g., a figure
      or value, which is ``missing`` when nothing records its origin.
    - ``source``: something no component makes, i.e., imported, created by
      a person, or ``missing`` an origin. One imported from somewhere only
      described, e.g., "a colleague's laptop", is ``unchecked``.

    An edge runs from what's made to the component, or the part of a
    document, that uses it. Copies made by ``map-paths`` stages are
    followed back to the original, so they add no nodes.

    ``stage_paths`` are each compiled stage's inputs and outputs, as
    ``calkit.pipeline.get_stage_inputs_and_outputs`` returns them.
    ``shown`` is what each document stage's source shows, each with a
    ``path``, ``kind``, and for a value, ``key``, and ``decks`` the same
    for PowerPoint decks no stage exports, by path. ``gap_paths`` are the
    paths with no origin, and ``typed_numbers`` what
    ``calkit.reproducibility.find_literals_in_project`` found.
    """
    import calkit
    import calkit.google
    from calkit.detect import DATASET_EXTENSIONS
    from calkit.dvc import detect_calkit_remote_type
    from calkit.latex import _GRAPHICS_EXTS
    from calkit.pipeline import get_calkit_stage_name, get_map_paths_source
    from calkit.provenance import (
        SOURCE_FIELDS,
        can_be_created_by_person,
        describe_source,
        import_is_checkable,
    )

    def under(path: str, parent: str) -> bool:
        # The project's own folder holds everything
        if parent in ("", "."):
            return True
        return path == parent or path.startswith(parent.rstrip("/") + "/")

    def get_path_kind(path: str) -> str:
        for list_name, kind in ARTIFACT_LIST_KINDS.items():
            if any(
                e["path"] == path for e in entries if e["list"] == list_name
            ):
                return kind
        ext = posixpath.splitext(path)[1].lower()
        if ext in _GRAPHICS_EXTS or ext == ".svg":
            return "figure"
        if ext in DATASET_EXTENSIONS or ext == ".tsv":
            return "dataset"
        return "file"

    def get_producer(path: str) -> tuple[str, str] | None:
        for name, (_, outs) in io.items():
            for out in outs:
                if under(path, out):
                    return name, out
        return None

    def add_node(node_id: str, **fields: Any) -> str:
        if node_id not in nodes:
            nodes[node_id] = {"id": node_id} | {
                k: v for k, v in fields.items() if v is not None
            }
        # Being cited says more about what something is than its name
        elif nodes[node_id].get("kind") == "file" and fields.get("kind"):
            nodes[node_id]["kind"] = fields["kind"]
        return node_id

    def add_edge(source: str, target: str) -> None:
        edges[(source, target)] = {"source": source, "target": target}

    def resolve(
        path: str,
        kind: str | None = None,
        key: str | None = None,
        gaps: bool = True,
    ) -> str | None:
        # The node a path, or a value in it, comes from, added if needed,
        # which with gaps includes one for a path with no origin
        for _ in range(20):
            produced = get_producer(path)
            if produced is None:
                break
            stage_name, out = produced
            if stage_name in component_ids:
                if out != path:
                    replaced_folders.add(out)
                return add_node(
                    path + (f"#{key}" if key else ""),
                    role="output",
                    kind=kind or get_path_kind(path),
                    label=key or posixpath.basename(path),
                    path=path,
                    key=key,
                    parent=component_ids[stage_name],
                    storage=storage.get(path),
                )
            src = get_map_paths_source(ck_stages.get(stage_name) or {}, path)
            if src is None:
                return None
            path = src
        covering = [e for e in entries if under(path, e["path"])]
        imported = next(
            (
                e["imported_from"]
                for e in covering
                if e.get("imported_from") is not None
            ),
            None,
        )
        created = any(
            e.get("created_by") is not None and can_be_created_by_person(path)
            for e in covering
        )
        if imported is None and not created:
            if not gaps or path not in gap_paths:
                return None
        origin = None
        if imported is not None:
            origin = "imported"
        elif created:
            origin = "created"
        return add_node(
            path + (f"#{key}" if key else ""),
            role="source",
            kind=kind or get_path_kind(path),
            label=key or posixpath.basename(path),
            path=path,
            key=key,
            origin=origin,
            origin_description=(
                imported.get("description") or describe_source(imported)
            )
            if isinstance(imported, dict)
            else imported
            if isinstance(imported, str)
            else None,
            missing=origin is None or None,
            # Said to be imported, but only described, so nobody else can
            # check it
            unchecked=(
                imported is not None and not import_is_checkable(imported)
            )
            or None,
        )

    ck_stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    if not isinstance(ck_stages, dict):
        ck_stages = {}
    entries = [
        entry | {"list": list_name}
        for list_name, items in ck_info.items()
        if isinstance(items, list)
        for entry in items
        if isinstance(entry, dict) and isinstance(entry.get("path"), str)
    ]
    environments = ck_info.get("environments") or {}
    if not isinstance(environments, dict):
        environments = {}
    # Where each output is kept, for those that say
    storage: dict[str, str] = {}
    for stage in ck_stages.values():
        for out in (
            (stage.get("outputs") or []) if isinstance(stage, dict) else []
        ):
            # One with no storage isn't kept anywhere
            if (
                isinstance(out, dict)
                and "path" in out
                and out.get("storage") in ("git", "dvc", "dvc-zip")
            ):
                path = posixpath.normpath(
                    posixpath.join(stage.get("wdir") or "", out["path"])
                )
                storage[path] = "git" if out["storage"] == "git" else "dvc"
    overleaf_sync = ck_info.get("overleaf_sync") or {}
    if not isinstance(overleaf_sync, dict):
        overleaf_sync = {}
    # Each stage's inputs and outputs, with its items' together, and those
    # of the stage detecting its inputs, since they're its own
    io: dict[str, tuple[list[str], list[str]]] = {}
    for name, (deps, outs) in stage_paths.items():
        base_deps, base_outs = io.setdefault(
            get_calkit_stage_name(name), ([], [])
        )
        base_deps += [d for d in deps if d not in base_deps]
        base_outs += [o for o in outs if o not in base_outs]
    # What detecting a stage's inputs writes, the stage reads
    for base_deps, base_outs in io.values():
        base_deps[:] = [d for d in base_deps if d not in base_outs]
    nodes: dict[str, dict] = {}
    edges: dict[tuple[str, str], dict] = {}
    # Folder outputs shown as the files in them that are used
    replaced_folders: set[str] = set()
    # Components, i.e., every stage but the ones that only copy
    component_ids: dict[str, str] = {}
    for name, stage in ck_stages.items():
        if not isinstance(stage, dict) or stage.get("kind") == "map-paths":
            continue
        stage_kind = str(stage.get("kind") or "")
        wdir = stage.get("wdir") or ""
        source_path = next(
            (
                posixpath.normpath(posixpath.join(wdir, stage[f]))
                for f in SOURCE_FIELDS
                if isinstance(stage.get(f), str)
            ),
            None,
        )
        kind = get_component_kind(stage_kind)
        _, outs = io.get(name, ([], []))
        # A document is named for what it's published or presented as
        if kind in ("document", "export"):
            for out in outs:
                if get_path_kind(out) in ("publication", "presentation"):
                    kind = get_path_kind(out)
        system = STAGE_KIND_SYSTEMS.get(stage_kind)
        url = None
        if stage_kind in calkit.google.STAGE_KINDS and isinstance(
            stage.get("url"), str
        ):
            url = stage["url"]
        component_ids[name] = add_node(
            f"stage:{name}",
            role="component",
            kind=kind,
            label=posixpath.basename(source_path) if source_path else name,
            path=source_path,
            stage=name,
            system=system,
            url=url,
            environment=stage.get("environment")
            if isinstance(stage.get("environment"), str)
            else None,
        )
    # A stage written straight into dvc.yaml is a component too, known
    # only by its name, leaving out Calkit's own, which start with "_"
    for name in io:
        if name not in ck_stages and not name.startswith("_"):
            component_ids[name] = add_node(
                f"stage:{name}",
                role="component",
                kind="command",
                label=name,
                stage=name,
            )
    # Decks presented straight from PowerPoint, rather than exported
    deck_ids = {
        path: add_node(
            f"deck:{path}",
            role="component",
            kind="presentation",
            label=posixpath.basename(path),
            path=path,
            system=STAGE_KIND_SYSTEMS["pptx-export"],
        )
        for path in decks or {}
    }
    # What each component makes
    for name, node_id in component_ids.items():
        for out in io.get(name, ([], []))[1]:
            if not out.startswith(".calkit/"):
                resolve(out)
    # A deck a stage makes, e.g., with python-pptx, is wired to it
    for path, node_id in deck_ids.items():
        if get_producer(path) is not None:
            if (src := resolve(path, gaps=False)) is not None:
                add_edge(src, node_id)
    # What each uses, and what each document or deck shows
    users = [
        (node_id, io.get(name, ([], []))[0], shown.get(name))
        for name, node_id in component_ids.items()
    ] + [
        (node_id, [], (decks or {})[path])
        for path, node_id in deck_ids.items()
    ]
    for node_id, deps, shown_parts in users:
        deps = [
            dep
            for dep in deps
            if not dep.startswith(".calkit/")
            and dep != "calkit.yaml"
            and dep != nodes[node_id].get("path")
        ]
        if shown_parts is None:
            for dep in deps:
                if (src := resolve(dep)) is not None:
                    add_edge(src, node_id)
            continue
        # A document's parts, then anything else it's built from
        parts = list(shown_parts)
        for dep in deps:
            if (
                not any(
                    under(part["path"], dep) or under(dep, part["path"])
                    for part in parts
                )
                and get_path_kind(dep) != "file"
            ):
                parts.append({"path": dep, "kind": get_path_kind(dep)})
        for part in parts:
            path, key = part["path"], part.get("key")
            # A part with no origin is itself what's missing one
            src = resolve(path, kind=part.get("kind"), key=key, gaps=False)
            if src is None and path not in gap_paths:
                # Written by the authors, e.g., a section's source
                continue
            part_id = add_node(
                f"{node_id}:{path}" + (f"#{key}" if key else ""),
                role="input",
                kind=part.get("kind") or get_path_kind(path),
                label=key or posixpath.basename(path),
                path=path,
                key=key,
                parent=node_id,
                missing=src is None or None,
            )
            if src is not None:
                add_edge(src, part_id)
    # Numbers typed into a document, which belong to the first one made
    # from that file's folder
    for finding_kind, findings in (typed_numbers or {}).items():
        for finding in findings:
            folder = posixpath.dirname(finding["file"])
            parent = next(
                (
                    node_id
                    for name, node_id in component_ids.items()
                    if name in shown
                    and under(
                        folder,
                        posixpath.dirname(nodes[node_id].get("path") or ""),
                    )
                ),
                None,
            )
            if parent is None:
                continue
            # A value the project computes is a missing connection; any
            # other number is only something to look over
            retyped = finding_kind == "retyped"
            add_node(
                f"{parent}:{finding['file']}:{finding['line']}"
                f":{finding['column']}",
                role="input",
                kind="value" if retyped else "typed-number",
                label=finding["value"],
                path=finding["file"],
                line=finding["line"],
                context=finding.get("context"),
                parent=parent,
                missing=retyped or None,
                suggested_source=finding.get("source"),
            )
    # What the project is for, tied to what answers it
    questions: list[dict[str, Any]] = []
    for n, question in enumerate(ck_info.get("questions") or []):
        if isinstance(question, str):
            question = {"question": question}
        if not isinstance(question, dict) or not question.get("question"):
            continue
        evidence = [
            ev
            for ev in question.get("evidence") or []
            if isinstance(ev, dict) and isinstance(ev.get("path"), str)
        ]
        answer = answers[n] if answers and n < len(answers) else None
        questions.append(
            {
                "id": f"question:{n}",
                "question": str(question["question"]).strip(),
                "hypothesis": question.get("hypothesis"),
                "answer": answer,
                "answered": bool(question.get("answer")),
                "n_evidence": len(evidence),
                "evidence": list(
                    dict.fromkeys(
                        made
                        for ev in evidence
                        if (made := resolve(posixpath.normpath(ev["path"])))
                    )
                ),
            }
        )
    cited = {
        node_id for question in questions for node_id in question["evidence"]
    }
    for folder in replaced_folders:
        if folder not in cited and not any(folder in edge for edge in edges):
            nodes.pop(folder, None)
    # Each Overleaf project holds the documents in the folder it syncs with
    systems = []
    for folder, sync in overleaf_sync.items():
        copied = [
            node_id
            for node_id in component_ids.values()
            if nodes[node_id].get("path")
            and under(nodes[node_id]["path"], posixpath.normpath(folder))
        ]
        if copied:
            systems.append(
                {
                    "id": f"overleaf:{folder}",
                    "kind": "overleaf",
                    "role": "copy",
                    "path": folder,
                    "url": sync.get("url") if isinstance(sync, dict) else None,
                    "components": copied,
                    "commands": [
                        SAVE_COMMAND + " --overleaf",
                        "calkit overleaf sync",
                    ],
                }
                | {
                    k: v
                    for k, v in (overleaf_statuses or {})
                    .get(folder, {})
                    .items()
                    if k
                    in ("n_files_to_push", "files_to_push", "never_synced")
                }
            )
    # Where the project's files go when saved, drawn as all going to the
    # hub, which passes them on to the Git host and any other storage, since
    # that's how to think of it, though Git pushes go straight to the host
    remotes = dvc_remotes or {}
    if git_url is not None or remotes:
        owner_and_name = (
            calkit.get_owner_and_name_from_git_url(git_url)
            if git_url is not None
            else None
        )
        project_name = "/".join(owner_and_name or [])
        # A project is named on the hub as it says, which a clone's Git
        # remote needn't match
        hub_name = (
            f"{ck_info['owner']}/{ck_info['name']}"
            if ck_info.get("owner") and ck_info.get("name")
            else project_name
        )
        systems.append(
            {
                "id": "hub",
                "kind": "calkit-hub",
                "role": "storage",
                "label": hub_name or None,
                "url": f"{hub_url.rstrip('/')}/{hub_name}"
                if hub_url and hub_name
                else None,
                "holds": "Everything saved",
                "storages": ["git", "dvc"],
                "commands": [SAVE_COMMAND, "calkit push"],
            }
        )
        if git_url is not None:
            on_github = "github.com" in git_url and owner_and_name is not None
            systems.append(
                {
                    "id": "git",
                    "kind": "github" if on_github else "git",
                    "role": "storage",
                    "via": "hub",
                    "label": project_name or git_url,
                    "url": f"https://github.com/{project_name}"
                    if on_github
                    else None,
                    "holds": "Code, text, small files",
                    "storages": ["git"],
                    "commands": [
                        SAVE_COMMAND,
                        "calkit push --no-dvc --no-docker",
                        "git push",
                    ],
                }
            )
        for name, url in remotes.items():
            # The hub's own storage is part of the hub
            if detect_calkit_remote_type(name, url) is not None:
                continue
            systems.append(
                {
                    "id": f"dvc:{name}",
                    "kind": "dvc",
                    "role": "storage",
                    "via": "hub",
                    "label": url,
                    "holds": "Data, large files",
                    "storages": ["dvc"],
                    "commands": [
                        SAVE_COMMAND,
                        "calkit push --no-git --no-docker",
                        "calkit dvc push",
                    ],
                }
            )
    # Each environment with the components that run in it, and the Docker
    # registries their images are pulled from, or pushed to if built here
    registries: dict[str, dict] = {}
    used_environments = []
    for name, env in environments.items():
        if not isinstance(env, dict):
            continue
        node_id = f"env:{name}"
        kind = str(env.get("kind") or "")
        used = [
            node["id"]
            for node in nodes.values()
            if node.get("environment") == name
        ]
        if used:
            used_environments.append(
                {
                    "id": node_id,
                    "name": name,
                    "kind": kind,
                    "remote": kind in REMOTE_ENVIRONMENT_KINDS,
                    "components": used,
                }
            )
        image = env.get("image")
        if kind != "docker" or not isinstance(image, str) or not used:
            continue
        first = image.split("/")[0]
        host = first if "/" in image and ("." in first or ":" in first) else ""
        registry = registries.setdefault(
            host or "docker.io",
            {
                "id": f"docker:{host or 'docker.io'}",
                "kind": "docker-registry",
                "role": "storage",
                "label": host or "Docker Hub",
                "holds": "Environment images",
                "environments": [],
                "commands": [],
            },
        )
        registry["environments"].append(node_id)
        # An image is only pushed if the project builds it
        if env.get("path") is not None and not registry["commands"]:
            registry["commands"] = [
                SAVE_COMMAND,
                "calkit push --no-git --no-dvc",
            ]
    return {
        "nodes": list(nodes.values()),
        "edges": list(edges.values()),
        "environments": used_environments,
        "questions": questions,
        "systems": systems + list(registries.values()),
    }


def get_project_graph(wdir: str = ".") -> dict[str, list[dict]]:
    """:func:`get_graph` for a project on disk, as its pipeline was last
    compiled.
    """
    import subprocess

    import calkit
    import calkit.config
    import calkit.dvc
    import calkit.git
    import calkit.google
    import calkit.hub
    import calkit.latex
    import calkit.markdown
    import calkit.pipeline
    import calkit.pptx
    import calkit.provenance
    import calkit.questions
    import calkit.reproducibility
    from calkit.browser_link import get_checkout_status

    def get_tracked_decks() -> list[str]:
        # The decks kept in Git or DVC, including in folders DVC tracks
        try:
            listed = subprocess.run(
                ["git", "ls-files", "-z", "--", "*.dvc"]
                + [f":(icase)*{ext}" for ext in DECK_EXTENSIONS],
                cwd=wdir,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.split("\0")
        except (OSError, subprocess.CalledProcessError):
            return []
        decks = []
        for path in filter(None, listed):
            if path.lower().endswith(DECK_EXTENSIONS):
                decks.append(path)
                continue
            try:
                with open(os.path.join(wdir, path)) as f:
                    outs = (calkit.ryaml.load(f) or {}).get("outs") or []
            except Exception:
                continue
            for out in outs:
                if not isinstance(out, dict) or not isinstance(
                    out.get("path"), str
                ):
                    continue
                out_path = posixpath.normpath(
                    posixpath.join(posixpath.dirname(path), out["path"])
                )
                if out_path.lower().endswith(DECK_EXTENSIONS):
                    decks.append(out_path)
                    continue
                for root, _, fnames in os.walk(os.path.join(wdir, out_path)):
                    rel = os.path.relpath(root, wdir).replace(os.sep, "/")
                    decks += [
                        posixpath.join(rel, fname)
                        for fname in fnames
                        if fname.lower().endswith(DECK_EXTENSIONS)
                    ]
        return decks

    def read_yaml(name: str) -> dict:
        fpath = os.path.join(wdir, name)
        if not os.path.isfile(fpath):
            return {}
        with open(fpath) as f:
            return calkit.ryaml.load(f) or {}

    ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    # With the stages exporting what documents show from Google
    try:
        source_stages = calkit.google.get_document_stages(ck_info, wdir=wdir)
    except ValueError:
        source_stages = {}
    if source_stages:
        pipeline = ck_info.get("pipeline") or {}
        ck_info = ck_info | {
            "pipeline": pipeline
            | {"stages": (pipeline.get("stages") or {}) | source_stages}
        }
    dvc_yaml, dvc_lock = read_yaml("dvc.yaml"), read_yaml("dvc.lock")
    # dvc.lock keeps entries for stages since removed or renamed
    dvc_lock = {
        "stages": calkit.pipeline.get_live_lock_stages(
            dvc_lock.get("stages") or {}, dvc_yaml.get("stages") or {}
        )
    }
    stage_paths = calkit.pipeline.get_stage_inputs_and_outputs(
        dvc_yaml, dvc_lock
    )
    ck_stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    # What each LaTeX document shows; other kinds only have their inputs
    shown: dict[str, list[dict]] = {}
    for name, stage in ck_stages.items():
        if not isinstance(stage, dict) or (
            stage.get("kind") not in DOCUMENT_STAGE_KINDS
        ):
            continue
        shown[name] = []
        target = stage.get("target_path")
        if stage.get("kind") == "markdown":
            shown[name] = [
                {"path": out["path"]}
                for source_name, source in source_stages.items()
                if source_name.startswith(
                    name + calkit.markdown.STAGE_NAME_SEPARATOR
                )
                for out in source["outputs"]
            ]
            continue
        if stage.get("kind") != "latex" or not isinstance(target, str):
            continue
        document = posixpath.join(stage.get("wdir") or "", target)
        _, components = calkit.latex.read_ck_usage(
            os.path.join(wdir, document)
        )
        cited = set()
        for c in components:
            rel, _ = calkit.latex.component_path(
                c, lambda p: os.path.isfile(os.path.join(wdir, p))
            )
            cited.add(rel or c.path)
            shown[name].append(
                {"path": rel or c.path, "kind": c.kind, "key": c.key}
            )
        shown[name] += [
            {"path": path}
            for path in calkit.latex.detect_inputs(document, wdir=wdir)
            if path not in cited
        ]
    # What each PowerPoint deck shows, whether a stage exports it or it's
    # presented as it is, i.e., listed or tracked with at least one link
    exported = set()
    for name, stage in ck_stages.items():
        if not isinstance(stage, dict) or stage.get("kind") != "pptx-export":
            continue
        if not isinstance(stage.get("source_path"), str):
            continue
        deck_path = posixpath.normpath(
            posixpath.join(stage.get("wdir") or "", stage["source_path"])
        )
        exported.add(deck_path)
        linked = calkit.pptx.get_linked_components(deck_path, wdir)
        if linked:
            shown[name] = [
                {"path": c.path, "kind": c.kind, "key": c.key} for c in linked
            ]
    listed = [
        posixpath.normpath(entry["path"])
        for entry in ck_info.get("presentations") or []
        if isinstance(entry, dict)
        and isinstance(entry.get("path"), str)
        and entry["path"].lower().endswith(DECK_EXTENSIONS)
    ]
    # A subproject's decks are in its own graph
    subproject_paths = [
        posixpath.normpath(entry["path"])
        for entry in ck_info.get("subprojects") or []
        if isinstance(entry, dict) and isinstance(entry.get("path"), str)
    ]
    decks: dict[str, list[dict]] = {}
    for deck_path in list(dict.fromkeys(listed + get_tracked_decks())):
        # One that isn't pulled can't be read
        if (
            deck_path in exported
            or not os.path.isfile(os.path.join(wdir, deck_path))
            or any(
                deck_path.startswith(sub.rstrip("/") + "/")
                for sub in subproject_paths
            )
        ):
            continue
        linked = calkit.pptx.get_linked_components(deck_path, wdir)
        if linked or deck_path in listed:
            decks[deck_path] = [
                {"path": c.path, "kind": c.kind, "key": c.key} for c in linked
            ]
    paths = [part["path"] for parts in shown.values() for part in parts]
    paths += [part["path"] for parts in decks.values() for part in parts]
    for deps, outs in stage_paths.values():
        paths += deps + outs
    gaps = calkit.provenance.find_project_provenance_gaps(
        list(dict.fromkeys(paths)), wdir=wdir, ck_info=ck_info
    )
    # Where the project is kept, without reaching the network
    try:
        git_url = ck_info.get("git_repo_url") or (
            calkit.git.get_repo(wdir).remote().url
        )
    except Exception:
        git_url = None
    try:
        overleaf_statuses = {
            status["path"]: status
            for status in get_checkout_status(wdir)["overleaf"]
        }
    except Exception:
        overleaf_statuses = {}
    try:
        hub_url = calkit.config.normalize_hub_url(
            str(ck_info.get("hub") or calkit.hub.get_hub_url())
        )
    except Exception:
        hub_url = None
    # Each question's answer as it reads with its evidence's values
    answers: list[str | None] = []
    for question in ck_info.get("questions") or []:
        try:
            rendered = calkit.questions.render_question(
                question, ck_info=ck_info, wdir=wdir
            )
        except Exception:
            rendered = question
        answer = rendered.get("answer") if isinstance(rendered, dict) else None
        answers.append(answer.strip() if isinstance(answer, str) else None)
    return get_graph(
        decks=decks,
        answers=answers,
        hub_url=hub_url,
        git_url=git_url,
        dvc_remotes=calkit.dvc.get_remotes(wdir),
        overleaf_statuses=overleaf_statuses,
        ck_info=ck_info,
        stage_paths=stage_paths,
        shown=shown,
        gap_paths={gap.path for gap in gaps},
        typed_numbers=calkit.reproducibility.find_literals_in_project(
            wdir, ck_info, dvc_yaml.get("stages") or {}
        ),
    )

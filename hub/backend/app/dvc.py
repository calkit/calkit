"""Functionality for working with DVC."""

import concurrent.futures
import glob
import io
import json
import logging
import os
import re
import subprocess
import sys
import threading
from typing import Any

import cachetools
import networkx as nx
from dvc.exceptions import DvcException
from dvc.fs import MemoryFileSystem
from dvc.repo import Repo
from dvc.repo.graph import get_pipelines
from dvc.utils import relpath

import calkit.dvc
import calkit.pipeline
from app.core import get_cli_env, ryaml
from app.models.core import SUBPROJECT_SEP
from app.storage import ProjectStorage, get_internal_storage

logging.basicConfig(level=logging.INFO)

logger = logging.getLogger(__name__)

# Teach DVC about the ck:// remote scheme, which projects use by default.
# This must happen before anything in this process validates a DVC config,
# since DVC memoizes its compiled config schema (dvc.config.
# get_compiled_schema) on first use. Without it, once something here has
# touched a DVC config (e.g. make_mermaid_diagram), every later ck:// config
# read in the same worker fails with "Unsupported URL type ck://", which is
# how project creation ended up 500ing after the project row was written.
calkit.dvc.register_ck_scheme()


def run_dvc_command(args: list[str], wdir: str, check: bool = False) -> int:
    """Run a DVC CLI command in a subprocess with ck:// support registered.

    Goes through ``calkit dvc`` rather than ``dvc`` directly so the child
    process registers the ck:// scheme; a plain ``dvc`` call fails in any
    project whose remote is ck://.
    """
    cmd = [sys.executable, "-m", "calkit", "dvc"] + args
    logger.info(f"Running {' '.join(cmd)} in {wdir}")
    if check:
        return subprocess.check_call(cmd, cwd=wdir, env=get_cli_env())
    return subprocess.call(cmd, cwd=wdir, env=get_cli_env())


# .dir contents by full object path, which differs per storage. Only the
# contents are kept, never a filesystem, whose credentials may expire.
_dvc_dir_cache: cachetools.LRUCache[str, list[dict[str, Any]]] = (
    cachetools.LRUCache[str, list[dict[str, Any]]](maxsize=512)
)
_dvc_dir_cache_lock = threading.Lock()


def read_dvc_dir_cached(
    fs: Any, dvc_dir_path: str
) -> list[dict[str, Any]] | None:
    """Read a DVC .dir object, caching its contents by path.

    Returns None if it doesn't exist, which isn't cached since the object
    may yet be pushed.
    """
    with _dvc_dir_cache_lock:
        contents = _dvc_dir_cache.get(dvc_dir_path)
    if contents is not None:
        return contents
    try:
        with fs.open(dvc_dir_path) as f:
            loaded: list[dict[str, Any]] = json.load(f)
    except FileNotFoundError:
        return None
    with _dvc_dir_cache_lock:
        _dvc_dir_cache[dvc_dir_path] = loaded
    return loaded


# Past this many arrows, labeling them hides the graph they're on
MAX_LABELED_EDGES = 30


def make_mermaid_diagram(pipeline: dict, params: dict | None = None) -> str:
    """Create a Mermaid diagram from a pipeline file (typically ``dvc.yaml``).

    DVC reads the pipeline from an in-memory filesystem, so nothing is
    written to disk and the process's working directory is left alone.
    """

    class RootedMemoryFileSystem(MemoryFileSystem):  # type: ignore[misc]
        # DVC resolves relative paths against this, so it has to be the
        # in-memory repo's root rather than the server's directory
        def getcwd(self) -> str:
            return "/"

    files = {"/dvc.yaml": pipeline}
    if params is not None:
        files["/params.yaml"] = params
    fs = RootedMemoryFileSystem(global_store=False)
    for fpath, content in files.items():
        buf = io.StringIO()
        ryaml.dump(content, buf)
        fs.pipe_file(fpath, buf.getvalue().encode())
    with Repo("/", fs=fs, uninitialized=True) as repo:
        try:
            graph = repo.index.graph
        except DvcException as e:
            # DVC names stages by their file's path relative to the
            # process's working directory, e.g., ../../dvc.yaml:name
            e.args = (str(e).replace(f"{relpath('/dvc.yaml')}:", ""),)
            raise
        # What each arrow carries: the upstream stage's outputs the
        # downstream one reads, or that contain or are inside what it reads
        carried: dict[tuple[str, str], list[str]] = {}
        for downstream, upstream in graph.edges:
            reads = [d.fs_path for d in downstream.deps]
            carried[(upstream.name, downstream.name)] = [
                out.fs_path.lstrip("/")
                for out in upstream.outs
                if any(
                    path == out.fs_path
                    or path.startswith(out.fs_path.rstrip("/") + "/")
                    or out.fs_path.startswith(path.rstrip("/") + "/")
                    for path in reads
                )
            ]
        graph = nx.relabel_nodes(graph, lambda stage: stage.name)
    # An item's own stage is drawn as the item, and the one detecting a
    # stage's inputs as the stage, wired to and from it
    detecting: dict[str, str] = {}
    shown_items: dict[str, str] = {}
    for name in map(str, graph.nodes):
        parsed = calkit.pipeline.parse_generated_stage_name(name)
        if parsed is not None and parsed[1] is None:
            detecting[name] = parsed[0]
        elif parsed is not None:
            shown_items[name] = calkit.pipeline.get_shown_stage_name(name)
    graph = nx.relabel_nodes(graph, shown_items)
    carried = {
        (shown_items.get(a, a), shown_items.get(b, b)): paths
        for (a, b), paths in carried.items()
    }
    names = [str(n) for n in graph.nodes]
    for name, stage_name in detecting.items():
        # One detecting an iterated stage's inputs is for all its items
        parents = (
            [stage_name]
            if stage_name in graph
            else [
                n
                for n in names
                if n.split("@")[0] == stage_name and n not in detecting
            ]
        )
        if not parents:
            continue
        for downstream, _ in list(graph.in_edges(name)):
            for p in parents:
                if downstream != p and downstream not in parents:
                    graph.add_edge(downstream, p)
                    carried[(p, downstream)] = list(
                        dict.fromkeys(
                            carried.get((p, downstream), [])
                            + carried.get((name, downstream), [])
                        )
                    )
        for _, upstream in list(graph.out_edges(name)):
            for p in parents:
                if upstream != p and upstream not in parents:
                    graph.add_edge(p, upstream)
                    carried[(upstream, p)] = list(
                        dict.fromkeys(
                            carried.get((upstream, p), [])
                            + carried.get((upstream, name), [])
                        )
                    )
        graph.remove_node(name)
        carried = {k: v for k, v in carried.items() if name not in k}
    # As DVC writes it, so node IDs and order match ``dvc dag --mermaid``,
    # but with names escaped, since they come from the repo and could
    # otherwise add Mermaid of their own, e.g., a click with a javascript: link,
    # with the arrows labeled by file name, a couple at most, unless there
    # are so many arrows that labels would bury the graph
    labeled = len(carried) <= MAX_LABELED_EDGES
    mermaid = "flowchart TD"
    total_nodes = 0
    for pipeline_graph in get_pipelines(graph):
        node_ids = {}
        for node in sorted(str(x) for x in pipeline_graph.nodes):
            total_nodes += 1
            node_ids[node] = f"node{total_nodes}"
            mermaid += f'\n\t{node_ids[node]}["{escape_mermaid_label(node)}"]'
        edges = sorted((str(a), str(b)) for b, a in pipeline_graph.edges)
        for a, b in edges:
            names = [os.path.basename(p) or p for p in carried.get((a, b), [])]
            label = "<br>".join(
                escape_mermaid_label(name) for name in names[:2]
            ) + (f"<br>+{len(names) - 2} more" if len(names) > 2 else "")
            arrow = f'-->|"{label}"|' if labeled and label else "-->"
            mermaid += f"\n\t{node_ids[a]}{arrow}{node_ids[b]}"
    return mermaid


def escape_mermaid_label(label: str) -> str:
    """Write everything but plain name characters as Mermaid entity codes,
    which it shows as the characters themselves.
    """
    return re.sub(
        r"[^A-Za-z0-9 _.@/:+-]", lambda m: f"#{ord(m.group())};", label
    )


def output_from_pipeline(
    path: str, stage_name: str, pipeline: dict, lock: dict
) -> dict | None:
    """Given a path and stage name, search through the DVC pipeline config and
    DVC lock files to see if the path exists as a DVC output.

    What is returned will look like a single DVC output object, e.g.,

        - path: environment.lock.yml
          hash: md5
          md5: cacb2fa264cff6fd46c76da5de7645ac
          size: 9536

    """
    stage = pipeline.get("stages", {}).get(stage_name.split("@")[0])
    if stage is None:
        return
    wdir = stage.get("wdir", "")
    outs = lock.get("stages", {}).get(stage_name, {}).get("outs", [])
    for out in outs:
        outpath = os.path.join(wdir, out["path"])
        if os.path.abspath(outpath) == os.path.abspath(path):
            out["path"] = path
            return out
    # If there's only one output, no need to check path if we don't have an
    # exact match
    if len(outs) == 1:
        return outs[0]


_MD5_RE = re.compile(r"[0-9a-f]{32}(\.dir)?")


def make_md5_fpaths(
    storage: ProjectStorage, owner_name: str, project_name: str, md5: str
) -> list[str]:
    """Paths a DVC object may be at in one storage, current layout first.

    Only the hub's own storage has objects in the legacy layout, without
    ``files/md5``, all of them from before any project had its own folder.
    """
    idx, rest = md5[:2], md5[2:]
    fpaths = [
        storage.make_project_path(
            owner_name, project_name, f"files/md5/{idx}/{rest}"
        )
    ]
    if storage.resource is None and storage.folder is None:
        top_name = project_name.split(SUBPROJECT_SEP, 1)[0]
        fpaths.append(
            f"{storage.data_prefix}/{owner_name}/{top_name}/{idx}/{rest}"
        )
    return fpaths


def find_md5_object(
    owner_name: str,
    project_name: str,
    md5: str,
    storage_locations: list[ProjectStorage] | None = None,
) -> tuple[ProjectStorage, str] | None:
    """Find the first storage holding a DVC object, and its path there.

    Storage locations are tried in order, defaulting to just the hub's own.

    Deliberately uncached: the result feeds pipeline staleness checks, where
    an object that has gone away must be observed as missing. Callers that
    resolve many artifacts at once should parallelize instead.
    """
    # The hash comes from the project's own dvc.lock or .dvc files, so it
    # is checked to be one before it goes into a storage path
    if not md5 or not _MD5_RE.fullmatch(md5):
        return None
    if storage_locations is None:
        storage_locations = [get_internal_storage()]
    for storage in storage_locations:
        for fpath in make_md5_fpaths(storage, owner_name, project_name, md5):
            try:
                if storage.fs.exists(fpath):
                    return storage, fpath
            except Exception as e:
                logger.warning(f"Failed existence check for {fpath}: {e}")
    return None


def find_dvc_files(start: str, max_depth=5) -> list[str]:
    """Find all DVC files in the repo."""
    res = []
    for i in range(max_depth):
        pattern = os.path.join(start, *["*"] * (i + 1), "*.dvc")
        res += glob.glob(pattern)
        res += glob.glob(pattern)
    return res


def expand_dvc_lock_outs(
    dvc_lock: dict,
    owner_name: str,
    project_name: str,
    get_sizes: bool = False,
    storage_locations: list[ProjectStorage] | None = None,
) -> dict:
    """Expand all outs in a DVC lock file.

    Will only pick up those in object storage, i.e., not ones that are
    committed to Git. Objects are looked up in ``storage_locations`` in order,
    defaulting to just the hub's own.

    Output dictionary structure will look like:

        {
            "figures/plot.png": {
                "path": "figures/plot.png",
                "hash": "md5",
                "md5": "d4cd33821c032be468a77d65873937bc",
                "size": 43613,
            },
            "data/raw": {
                "path": "data/raw",
                "hash": "md5",
                "md5": "d0b6bbbdd9a3dcd765978cda2c754fe7.dir",
                "size": 55354,
                "nfiles": 2,
                "children": [
                    "data/raw/file1.h5...
                ]
            },
            "data/raw/file1.h5": {
                "path": "data/raw/file1.h5",
                "md5": "c3dddc7bf94809e09559b0ae327037f7",
            },
            "data/raw/file2.h5": {
                "path": "data/raw/file2.h5",
                "md5": "d3dddc7bf94809e09669b0ae327037f7",
            }
        }

    """
    if storage_locations is None:
        storage_locations = [get_internal_storage()]
    stages = dvc_lock.get("stages", {})
    dvc_lock_outs = {}
    # Collect all unique .dir md5s upfront, along with every path each may
    # be at: each storage's current layout, then its legacy one
    dir_md5s: set[str] = set()
    for stage_name, stage in stages.items():
        for out in stage.get("outs", []):
            md5 = out.get("md5", "")
            if md5 and md5.endswith(".dir"):
                dir_md5s.add(md5)
    md5_to_candidates: dict[str, list[tuple[Any, str]]] = {
        md5: [
            (storage.fs, fpath)
            for storage in storage_locations
            for fpath in make_md5_fpaths(
                storage, owner_name, project_name, md5
            )
        ]
        for md5 in dir_md5s
    }

    def _try_read(candidate: tuple[Any, str]) -> list[dict[str, Any]] | None:
        fs, path = candidate
        try:
            return read_dvc_dir_cached(fs, path)
        except Exception as e:
            logger.warning(f"Failed to read {path}: {e}")
            return None

    # Candidates are read in parallel rounds, each only for md5s earlier ones
    # missed
    md5_to_contents: dict[str, list[dict[str, Any]]] = {}
    missing = sorted(dir_md5s)
    n_candidates = max((len(c) for c in md5_to_candidates.values()), default=0)
    for i in range(n_candidates):
        if not missing:
            break
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            results = list(
                executor.map(
                    _try_read, (md5_to_candidates[md5][i] for md5 in missing)
                )
            )
        for md5, contents in zip(missing, results):
            if contents is not None:
                md5_to_contents[md5] = contents
        missing = [md5 for md5 in missing if md5 not in md5_to_contents]
    dvc_md5_sizes: dict[str, int | None] = {}
    md5_to_object: dict[str, tuple[ProjectStorage, str] | None] = {}

    def _find_object(md5: str) -> tuple[ProjectStorage, str] | None:
        if md5 not in md5_to_object:
            md5_to_object[md5] = find_md5_object(
                owner_name=owner_name,
                project_name=project_name,
                md5=md5,
                storage_locations=storage_locations,
            )
        return md5_to_object[md5]

    for stage_name, stage in stages.items():
        for out in stage.get("outs", []):
            outpath = out["path"]
            md5 = out.get("md5", "")
            # If this is a directory, try to fetch its file from object storage
            # so we can read off all of the sub-outs
            if md5 and md5.endswith(".dir"):
                if md5 in md5_to_contents:
                    dvc_dir_contents = md5_to_contents[md5]
                    dvc_lock_outs[outpath] = out
                    dvc_lock_outs[outpath]["dirname"] = os.path.dirname(
                        outpath
                    )
                    dvc_lock_outs[outpath]["type"] = "dir"
                    dvc_lock_outs[outpath]["stage"] = stage_name
                    if "children" not in dvc_lock_outs[outpath]:
                        dvc_lock_outs[outpath]["children"] = []
                    # Handle the fact that DVC relpaths could actually be in
                    # subdirectories, so we need to also ensure these subdirs
                    # make it
                    # TODO: This only works one level deep--should be recursive
                    for dvc_obj in dvc_dir_contents:
                        relpath = dvc_obj["relpath"]
                        fname = os.path.basename(relpath)
                        subdir = os.path.dirname(relpath)
                        md5 = dvc_obj.get("md5")
                        if get_sizes and md5 not in dvc_md5_sizes:
                            found = _find_object(md5) if md5 else None
                            if found is None:
                                dvc_md5_sizes[md5] = None
                                continue
                            storage_i, fpath_i = found
                            try:
                                size = storage_i.fs.size(fpath_i)
                            except Exception as e:
                                logger.warning(
                                    f"Failed to get size for {fpath_i}: {e}"
                                )
                            dvc_md5_sizes[md5] = size
                        if subdir:
                            subdir_full_relpath = os.path.join(outpath, subdir)
                            if subdir_full_relpath not in dvc_lock_outs:
                                dvc_lock_outs[subdir_full_relpath] = dict(
                                    type="dir",
                                    children=[],
                                    dirname=outpath,
                                    stage=stage_name,
                                )
                            dvc_lock_outs[subdir_full_relpath][
                                "children"
                            ].append(
                                dict(
                                    relpath=fname,
                                    md5=md5,
                                    type="file",
                                    dirname=subdir_full_relpath,
                                    stage=stage_name,
                                    size=dvc_md5_sizes.get(md5),
                                )
                            )
                            if (
                                subdir_full_relpath
                                not in dvc_lock_outs[outpath]["children"]
                            ):
                                dvc_lock_outs[outpath]["children"].append(
                                    dict(
                                        relpath=subdir,
                                        type="dir",
                                        stage=stage_name,
                                        dirname=outpath,
                                    )
                                )
                        else:
                            subdir_full_relpath = outpath
                        full_relpath = os.path.join(outpath, relpath)
                        dvc_lock_outs[full_relpath] = dvc_obj | dict(
                            dirname=subdir_full_relpath,
                            type="file",
                            stage=stage_name,
                            relpath=fname,
                            path=full_relpath,
                            size=dvc_md5_sizes.get(md5),
                        )
            else:
                dvc_lock_outs[outpath] = out | dict(
                    dirname=os.path.dirname(outpath),
                    type="file",
                    stage=stage_name,
                )
    return dvc_lock_outs


def drop_stale_lock_stages(
    dvc_lock: dict[str, Any], dvc_yaml: dict[str, Any]
) -> dict[str, Any]:
    """The lock with entries for stages no longer in dvc.yaml removed.

    A stage that was renamed or deleted leaves its entry behind in
    dvc.lock, and when it wrote the same output path as a live stage the
    two disagree about the file's hash. DVC resolves the path through the
    live stage, and so must the hub, or it looks for an object that was
    never pushed. A `foreach` stage locks as ``name@key``, which counts as
    ``name`` being present.
    """
    stages = dvc_lock.get("stages") if isinstance(dvc_lock, dict) else None
    live = dvc_yaml.get("stages") if isinstance(dvc_yaml, dict) else None
    if not isinstance(stages, dict) or not isinstance(live, dict):
        return dvc_lock
    kept = {
        name: stage
        for name, stage in stages.items()
        if name in live or name.split("@", 1)[0] in live
    }
    if len(kept) == len(stages):
        return dvc_lock
    return {**dvc_lock, "stages": kept}

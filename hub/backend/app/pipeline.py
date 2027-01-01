"""Pipeline staleness detection.

Determines whether each stage in a project's DVC pipeline is up-to-date,
stale, not-run, or unknown, by diffing the committed ``dvc.yaml`` and
``dvc.lock`` against the repo tree and object storage. The pipeline's
object storage (Calkit remote) is treated as authoritative for
DVC-tracked outputs since the API clones never ``dvc fetch``.

Designed to be self-contained and easily swapped for a richer
implementation later (e.g., one that can validate environments or detect
when ``dvc.yaml`` needs recompiling from ``calkit.yaml``).
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import posixpath
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath
from typing import Any, Literal, NamedTuple

import ruamel.yaml
from pydantic import BaseModel, Field, ValidationError

import calkit.file_parts
import calkit.notebooks
import calkit.pipeline
from app import cache
from app.core import load_yaml_fast
from app.dvc import _MD5_RE, find_md5_object, make_md5_fpaths
from app.git import RepoTree, get_repo_tree_for_ref, resolve_commit_sha
from app.storage import ProjectStorage

logger = logging.getLogger(__name__)

_yaml = ruamel.yaml.YAML(typ="safe")

StatusLiteral = Literal[
    "up-to-date", "stale", "not-run", "unknown", "always-run", "frozen"
]
OverallStatusLiteral = Literal["up-to-date", "stale", "unknown"]

# Object-storage existence checks are the dominant cost in
# compute_stage_statuses. We both parallelize them within a computation and
# cache the whole result keyed by a content token (the tree/commit SHA) so
# repeat reads of the same ref only re-check outputs that were missing.
_STORAGE_CHECK_MAX_WORKERS = 16
_STAGE_STATUS_CACHE_MAX = 64
# TTL bounds the one non-deterministic dimension left after re-checking
# missing outputs: objects deleted from storage after an entry was written
# (the SHA pins everything in the tree itself).
_STAGE_STATUS_CACHE_TTL_S = 600
# In the shared cache's keys, so changing how statuses are worked out drops
# those computed before
_STAGE_STATUS_CACHE_VERSION = "stage-statuses-v2"
# Statuses, plus the md5s of the outputs they found missing from storage
_CachedStatuses = tuple[dict[str, "StageStatus"], list[str]]
_stage_status_cache: "OrderedDict[str, tuple[float, _CachedStatuses]]" = (
    OrderedDict()
)
# Sync endpoints run in a threadpool, so cache reads/evictions/writes can happen
# concurrently. Guard every mutation with this lock to keep the OrderedDict and
# its LRU order consistent.
_stage_status_cache_lock = threading.Lock()


class StageStatus(BaseModel):
    """Status for a single pipeline stage."""

    status: StatusLiteral
    modified_command: bool = False
    modified_inputs: list[str] = Field(default_factory=list)
    modified_outputs: list[str] = Field(default_factory=list)
    missing_outputs: list[str] = Field(default_factory=list)


def _get_base_stage_name(name: str) -> str:
    return name.split("@")[0]


def _is_dir_md5(md5: str | None) -> bool:
    return bool(md5) and md5.endswith(".dir")


def _get_uncached_out_paths(dvc_stage: dict | None) -> set[str]:
    """Paths of a dvc.yaml stage's outs declared ``cache: false``.

    DVC records these in dvc.yaml as ``{path: {cache: false, ...}}`` but not in
    dvc.lock. They are never pushed to the DVC cache/object storage and are
    often gitignored, so the hub can't observe them.
    """
    paths: set[str] = set()
    if not isinstance(dvc_stage, dict):
        return paths
    for out in dvc_stage.get("outs") or []:
        if isinstance(out, dict):
            for out_path, opts in out.items():
                if isinstance(opts, dict) and opts.get("cache") is False:
                    paths.add(out_path)
    return paths


def _declared_paths(dvc_stage: dict[str, Any] | None, key: str) -> set[str]:
    """Literal paths a dvc.yaml stage declares under ``deps`` or ``outs``.

    A ``foreach`` stage keeps its definition under ``do``. Paths that are
    still templated, e.g., ``runs/${item.date}/out.log``, are left out, since
    they can't be compared with the lock without resolving the template.
    """
    paths: set[str] = set()
    if not isinstance(dvc_stage, dict):
        return paths
    definition = dvc_stage.get("do", dvc_stage)
    if not isinstance(definition, dict):
        return paths
    for item in definition.get(key) or []:
        for name in list(item) if isinstance(item, dict) else [item]:
            if isinstance(name, str) and "${" not in name:
                paths.add(name.rstrip("/"))
    return paths


def _has_templated_paths(dvc_stage: dict[str, Any] | None, key: str) -> bool:
    """Whether a dvc.yaml stage declares any templated ``deps`` or ``outs``."""
    if not isinstance(dvc_stage, dict):
        return False
    definition = dvc_stage.get("do", dvc_stage)
    if not isinstance(definition, dict):
        return False
    return any(
        isinstance(name, str) and "${" in name
        for item in definition.get(key) or []
        for name in (list(item) if isinstance(item, dict) else [item])
    )


def _safe_yaml_load(data: bytes) -> dict | None:
    try:
        return _yaml.load(io.BytesIO(data))
    except Exception as e:
        logger.warning(f"Failed to parse YAML: {e}")
        return None


def _read_dvc_pointer_md5(tree: RepoTree, path: str) -> str | None:
    """Return the md5 stored in ``<path>.dvc`` if present."""
    dvc_path = path + ".dvc"
    if not tree.is_file(dvc_path):
        return None
    data = _safe_yaml_load(tree.read_bytes(dvc_path))
    if not data:
        return None
    outs = data.get("outs") or []
    if not outs:
        return None
    return outs[0].get("md5")


def _hash_tree_file(tree: RepoTree, path: str) -> str | None:
    if not tree.is_file(path):
        return None
    try:
        return hashlib.md5(tree.read_bytes(path)).hexdigest()
    except Exception as e:
        logger.warning(f"Failed to hash {path}: {e}")
        return None


def _md5_in_object_storage(
    md5: str | None,
    owner_name: str,
    project_name: str,
    storage_locations: list[ProjectStorage],
) -> bool:
    if not md5:
        return False
    try:
        return (
            find_md5_object(
                owner_name=owner_name,
                project_name=project_name,
                md5=md5,
                storage_locations=storage_locations,
            )
            is not None
        )
    except Exception as e:
        logger.warning(f"Object storage existence check failed for {md5}: {e}")
        return False


def _check_storage_presence(
    md5s: set[str],
    owner_name: str,
    project_name: str,
    storage_locations: list[ProjectStorage],
) -> dict[str, bool]:
    """Whether each of ``md5s`` is in any of a project's storage locations.

    Every layout `app.dvc.make_md5_fpaths` names puts an object at
    ``<project prefix>/<idx>/<rest>``, with ``idx`` its md5's first two
    characters, so listing only the directories these md5s fall in answers
    for all of them. That is at most 256 small listings, run in parallel,
    however much history the project has pushed, where listing the whole
    project grows with every object ever stored.
    """
    by_idx: dict[str, set[str]] = {}
    for m in md5s:
        # The hash comes from the project's own dvc.lock, so it is checked to
        # be one before it goes into a storage path
        if _MD5_RE.fullmatch(m):
            by_idx.setdefault(m[:2], set()).add(m)

    def check_idx(idx: str, group: set[str]) -> set[str]:
        found: set[str] = set()
        # Every layout in every storage, as `app.dvc.make_md5_fpaths` names
        # them, where an md5 of just ``idx`` gives the directory
        for storage in storage_locations:
            for dir_path in make_md5_fpaths(
                storage, owner_name, project_name, idx
            ):
                remaining = group - found
                if not remaining:
                    return found & group
                dir_path = dir_path.rstrip("/")
                try:
                    keys = storage.fs.find(dir_path)
                except FileNotFoundError:
                    continue
                except Exception as e:
                    logger.warning(
                        f"Failed to list object storage {dir_path}: {e}"
                    )
                    # Probing checks every storage and layout, so nothing is
                    # left after it
                    found |= {
                        m
                        for m in remaining
                        if _md5_in_object_storage(
                            m, owner_name, project_name, storage_locations
                        )
                    }
                    return found & group
                # Keys come back without the scheme `dir_path` carries, so
                # match on the trailing <idx>/<rest> only
                for key in keys:
                    parts = key.rsplit("/", 2)
                    if len(parts) == 3 and parts[1] == idx:
                        found.add(idx + parts[2])
        return found & group

    present: set[str] = set()
    if by_idx:
        workers = min(_STORAGE_CHECK_MAX_WORKERS, len(by_idx))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for found in ex.map(lambda item: check_idx(*item), by_idx.items()):
                present |= found
    return {m: m in present for m in md5s}


def _precompute_storage_presence(
    dvc_lock: dict[str, Any],
    owner_name: str,
    project_name: str,
    storage_locations: list[ProjectStorage],
) -> dict[str, bool]:
    """Existence in object storage for every out md5.

    Only outs: a dep's current hash comes from the tree or the out that
    produces it, so its own presence in storage is never consulted.
    Returns a ``{md5: present}`` map; md5s absent from the map are treated
    as not present by callers.
    """
    md5s: set[str] = set()
    for stage in (dvc_lock.get("stages") or {}).values():
        for entry in stage.get("outs") or []:
            m = entry.get("md5") or entry.get("hash")
            if m:
                md5s.add(m)
    if not md5s:
        return {}
    return _check_storage_presence(
        md5s, owner_name, project_name, storage_locations
    )


def _build_stage_status_cache_key(
    owner_name: str, project_name: str, cache_token: str | None
) -> str | None:
    if not cache_token:
        return None
    h = hashlib.sha1()
    h.update(owner_name.encode())
    h.update(b"\0")
    h.update(project_name.encode())
    h.update(b"\0")
    h.update(cache_token.encode())
    return h.hexdigest()


def _stage_status_cache_get(cache_key: str) -> _CachedStatuses | None:
    with _stage_status_cache_lock:
        cached = _stage_status_cache.get(cache_key)
        if cached is not None:
            cached_at, value = cached
            if time.monotonic() - cached_at <= _STAGE_STATUS_CACHE_TTL_S:
                _stage_status_cache.move_to_end(cache_key)
                return value
            del _stage_status_cache[cache_key]
    # Missing from this worker's memory doesn't mean nobody has computed it:
    # with several workers, the odds are it was another one. Fall through to
    # the shared cache before paying for the object-storage checks again.
    shared_key = cache.make_key(_STAGE_STATUS_CACHE_VERSION, cache_key)
    shared = cache.get_json(shared_key)
    if shared is None:
        return None
    try:
        value = (
            {
                k: StageStatus.model_validate(v)
                for k, v in shared["statuses"].items()
            },
            [str(m) for m in shared["missing_md5s"]],
        )
    except (ValidationError, AttributeError, KeyError, TypeError) as e:
        # Written by an older shape of StageStatus. Drop it rather than
        # step over it: leaving it means warning and recomputing on every
        # request until it expires.
        logger.warning(f"Discarding unreadable cached stage statuses: {e}")
        cache.delete(shared_key)
        return None
    with _stage_status_cache_lock:
        _stage_status_cache[cache_key] = (time.monotonic(), value)
        _stage_status_cache.move_to_end(cache_key)
        if len(_stage_status_cache) > _STAGE_STATUS_CACHE_MAX:
            _stage_status_cache.popitem(last=False)
    return value


def _stage_status_cache_put(cache_key: str, value: _CachedStatuses) -> None:
    with _stage_status_cache_lock:
        _stage_status_cache[cache_key] = (time.monotonic(), value)
        _stage_status_cache.move_to_end(cache_key)
        if len(_stage_status_cache) > _STAGE_STATUS_CACHE_MAX:
            _stage_status_cache.popitem(last=False)
    statuses, missing_md5s = value
    cache.set_json(
        cache.make_key(_STAGE_STATUS_CACHE_VERSION, cache_key),
        {
            "statuses": {k: v.model_dump() for k, v in statuses.items()},
            "missing_md5s": missing_md5s,
        },
        ttl=_STAGE_STATUS_CACHE_TTL_S,
    )


def _build_outs_index(
    lock_stages: dict, wdirs: dict[str, str | None] | None = None
) -> dict[str, str | None]:
    """Map out path, from the project root, -> md5 across the given lock
    stages, with each stage's out paths taken from its ``wdirs`` entry.

    Pass only the stages that belong to the current pipeline (see
    ``calkit.pipeline.get_live_lock_stages``). A dead entry left in the lock often claims the
    same out path as the stage that replaced it, with the md5 from whenever it
    last ran, and later entries win here -- so including them resolves a dep to
    a hash nothing has produced in a while and flags its consumers stale.
    """
    out_map: dict[str, str | None] = {}
    for name, stage in lock_stages.items():
        wdir = (wdirs or {}).get(name) or ""
        for out in stage.get("outs") or []:
            p = out.get("path")
            if p:
                out_map[posixpath.normpath(posixpath.join(wdir, p))] = out.get(
                    "md5"
                )
    return out_map


def _resolve_current_dep_md5(
    path: str,
    tree: RepoTree,
    outs_index: dict[str, str | None],
) -> str | None:
    """Current md5 for a dep path, or None if it can't be observed.

    Committed content wins: a producing stage's recorded out md5
    (``outs_index``) can be stale -- e.g. non-deterministic notebook cleaning
    leaves the cleaning stage's lock entry out of sync with the committed,
    regenerated file -- so only fall back to it when the file isn't in the git
    tree (a gitignored DVC pipeline output).
    """
    ptr = _read_dvc_pointer_md5(tree, path)
    if ptr is not None:
        return ptr
    if tree.is_file(path):
        return _hash_tree_file(tree, path)
    if path in outs_index:
        return outs_index[path]
    cleaned = _cleaned_notebook_md5(path, tree)
    if cleaned is not None:
        return cleaned
    return None


CLEANED_NOTEBOOKS_DIR = ".calkit/notebooks/cleaned/"
# Where Calkit writes files every compile makes on each machine, which are
# never committed, e.g., parts of files and schedules' current periods
LOCAL_DIR = ".calkit/local/"


def _is_local_dep(path: str) -> bool:
    return path.startswith(LOCAL_DIR) or f"/{LOCAL_DIR}" in path


def _file_part_md5(
    path: str,
    tree: RepoTree,
    sources: dict[str, dict | None],
    part_readers: dict[str, Callable[[str], Any] | None],
) -> str | None:
    """The md5 a part of a file would have, worked out from that file at
    the ref, since parts are written by every compile and never committed,
    or None for anything else under ``.calkit/local``, e.g., a schedule's
    current period, which the hub can't check, or one whose file is kept
    with DVC. It's empty if the file or the part is gone. ``sources`` and
    ``part_readers`` keep each file read, since a stage can read many parts
    of one.
    """
    parsed = calkit.file_parts.parse_path(path)
    if parsed is None:
        return None
    source, section, item = parsed
    source = posixpath.normpath(source)
    if calkit.file_parts.is_from_source(source, section):
        if source not in part_readers:
            part_readers[source] = None
            if tree.is_file(source):
                try:
                    part_readers[source] = calkit.file_parts.read_source(
                        tree.read_bytes(source), source
                    )
                except ValueError as e:
                    logger.warning(f"Could not read a file's parts: {e}")
            elif any(
                tree.is_file(f"{p}.dvc")
                for p in [source, *map(str, PurePosixPath(source).parents)]
            ):
                return None
        get_part = part_readers[source]
        # One that's gone or can't be read isn't what the stage ran with
        if get_part is None:
            return ""
        try:
            return calkit.file_parts.get_md5(get_part, section)
        except ValueError as e:
            logger.warning(f"Could not read part of a file: {e}")
            return ""
    if source not in sources:
        sources[source] = (
            _safe_yaml_load(tree.read_bytes(source))
            if tree.is_file(source)
            else None
        )
    ck_info = sources[source]
    if ck_info is None:
        return None
    try:
        data = calkit.file_parts.get_calkit_yaml_data(ck_info, section, item)
    except Exception as e:
        logger.warning(f"Could not read part of {source}: {e}")
        return ""
    # A reference with no values has no part, so nothing to compare
    if section == calkit.file_parts.REFERENCE_VALUES and data is None:
        return None
    text = calkit.file_parts.dump(data)
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _cleaned_notebook_md5(path: str, tree: RepoTree) -> str | None:
    """The md5 a cleaned-notebook dep would have, from the source notebook.

    Cleaned notebooks are generated on the fly by ``calkit run`` and never
    committed, so the dep can't be read; but its content is a function of
    the committed notebook, so its hash can be computed. Without this an
    edit to a notebook in the app never showed its stage as stale.
    """
    if not path.startswith(CLEANED_NOTEBOOKS_DIR):
        return None
    source = path[len(CLEANED_NOTEBOOKS_DIR) :]
    if not tree.is_file(source):
        return None
    try:
        nb = json.loads(tree.read_bytes(source))
    except Exception as e:
        logger.warning(f"Could not parse notebook {source}: {e}")
        return None
    # Written as ``calkit run`` writes it, which is what makes this hash
    # match the lock's
    text = calkit.notebooks.get_cleaned_notebook_text(nb)
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _get_nested(data: dict | None, dotted_key: str):
    cur = data
    for part in dotted_key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _normalize_cmd(cmd) -> str | None:
    if cmd is None:
        return None
    if isinstance(cmd, list):
        return " && ".join(str(c) for c in cmd).strip()
    return str(cmd).strip()


def compute_stage_statuses(
    dvc_yaml: dict,
    dvc_lock: dict,
    tree: RepoTree,
    owner_name: str,
    project_name: str,
    storage_locations: list[ProjectStorage] | None = None,
    cache_token: str | None = None,
) -> dict[str, StageStatus]:
    """Compute per-stage status for a pipeline.

    Keys are stage names as they appear in ``dvc.lock`` (including
    ``@``-expansions for matrix/foreach stages). Stages declared in
    ``dvc.yaml`` but never run are reported with status ``not-run`` under
    their base name.

    When ``cache_token`` is given (a content-identifying token such as the
    tree/commit SHA the inputs were read from), the result is cached so repeat
    calls for the same ref only re-check the outputs it found missing from
    object storage, so a push shows up on the next call. The token must change
    whenever any tracked file does -- a commit/tree SHA does, the ``dvc.lock``
    bytes alone do NOT (a dep can change while the lock stays the same, which
    is exactly what staleness detects).

    ``storage_locations`` are where to check output presence, in order; when omitted
    it's just the hub's own storage.
    """

    def log_timing(
        cache_outcome: str, storage_s: float, **fields: int
    ) -> None:
        # Structured so Grafana can chart it from Loki by cache outcome
        logger.info(
            f"Stage statuses for {owner_name}/{project_name}: {cache_outcome}",
            extra={
                "pipeline_status_cache": cache_outcome,
                "owner_name": owner_name,
                "project_name": project_name,
                "duration_ms": round((time.perf_counter() - start) * 1000, 2),
                "storage_ms": round(storage_s * 1000, 2),
                **fields,
            },
        )

    start = time.perf_counter()
    # A project can be moved, and another take its name, so its folder says
    # which one's pipeline this is
    cache_key = _build_stage_status_cache_key(
        owner_name,
        project_name,
        f"{cache_token}:{tree.folder}"
        if cache_token and tree.folder
        else cache_token,
    )
    hit = _stage_status_cache_get(cache_key) if cache_key else None
    if hit is not None and not hit[1]:
        log_timing("hit", 0, md5s_checked=0, md5s_missing=0)
        return hit[0]
    if storage_locations is None:
        from app.storage import get_internal_storage

        storage_locations = [get_internal_storage()]
    cache_outcome = "uncached" if cache_key is None else "miss"
    storage_s = 0.0
    if hit is not None:
        # Pushing a missing output makes its stage current without changing
        # the token, so look for just those before trusting the cached result
        storage_start = time.perf_counter()
        pushed = _check_storage_presence(
            set(hit[1]), owner_name, project_name, storage_locations
        )
        storage_s += time.perf_counter() - storage_start
        if not any(pushed.values()):
            log_timing(
                "hit-missing-rechecked",
                storage_s,
                md5s_checked=len(hit[1]),
                md5s_missing=len(hit[1]),
            )
            return hit[0]
        cache_outcome = "hit-missing-pushed"
    lock_stages = dvc_lock.get("stages") or {}
    yaml_stages = dvc_yaml.get("stages") or {}
    live_lock_stages = calkit.pipeline.get_live_lock_stages(
        lock_stages, yaml_stages
    )
    # Lock paths are from each stage's wdir
    stage_wdirs: dict[str, str | None] = {}
    for name in live_lock_stages:
        yaml_stage = yaml_stages.get(_get_base_stage_name(name))
        if isinstance(yaml_stage, dict):
            stage_wdirs[name] = yaml_stage.get("wdir")
    outs_index = _build_outs_index(live_lock_stages, stage_wdirs)
    storage_start = time.perf_counter()
    presence = _precompute_storage_presence(
        {"stages": live_lock_stages},
        owner_name,
        project_name,
        storage_locations,
    )
    storage_s += time.perf_counter() - storage_start
    # DVC outputs that calkit stores as a zip live under .calkit/zip/, not at
    # the standard files/md5 object path, so the md5 presence check above can't
    # find them. Treat any output whose workspace path is zip-mapped as present
    # so zip-stored stages aren't wrongly flagged stale (calkit status sees the
    # real files locally, so it reports them up to date).
    zip_workspace_paths: set[str] = set()
    try:
        if tree.is_file(".calkit/zip/paths.json"):
            zip_map = (
                json.loads(tree.read_bytes(".calkit/zip/paths.json")) or {}
            )
            zip_workspace_paths = {k.rstrip("/") for k in zip_map}
    except Exception as e:
        logger.warning(f"Failed to read .calkit/zip/paths.json: {e}")
    result: dict[str, StageStatus] = {}
    locked_bases = {_get_base_stage_name(n) for n in lock_stages.keys()}
    for stage_name in yaml_stages.keys():
        if stage_name.startswith("_"):
            continue
        if stage_name not in locked_bases:
            result[stage_name] = StageStatus(status="not-run")
    # What a later call has to look for in storage to trust a cached result
    missing_md5s: set[str] = set()
    # Files parts of which stages read, as read at the ref
    ck_sources: dict[str, dict | None] = {}
    part_readers: dict[str, Callable[[str], Any] | None] = {}
    for stage_name, lock_stage in live_lock_stages.items():
        base = _get_base_stage_name(stage_name)
        yaml_stage = yaml_stages[base]
        modified_command = False
        modified_inputs: list[str] = []
        modified_outputs: list[str] = []
        missing_outputs: list[str] = []
        yaml_cmd = _normalize_cmd(
            yaml_stage.get("cmd") if isinstance(yaml_stage, dict) else None
        )
        lock_cmd = _normalize_cmd(lock_stage.get("cmd"))
        if (
            yaml_cmd is not None
            and lock_cmd is not None
            and "${" not in yaml_cmd
            and yaml_cmd != lock_cmd
        ):
            modified_command = True
        stage_wdir = (
            yaml_stage.get("wdir") if isinstance(yaml_stage, dict) else None
        )
        # DVC only reads locked hashes for deps dvc.yaml still declares, so
        # one dropped since, e.g., calkit.yaml, can't make the stage stale.
        # A templated declaration can't be matched, so keeps them all.
        declared_deps = _declared_paths(yaml_stage, "deps")
        if _has_templated_paths(yaml_stage, "deps"):
            declared_deps = None
        for dep in lock_stage.get("deps") or []:
            dep_path = dep.get("path")
            lock_md5 = dep.get("md5") or dep.get("hash")
            if not dep_path:
                continue
            if (
                declared_deps is not None
                and dep_path.rstrip("/") not in declared_deps
            ):
                continue
            project_path = posixpath.normpath(
                posixpath.join(str(stage_wdir or ""), dep_path)
            )
            if _is_local_dep(project_path):
                # Not in the checkout, so never missing: a part of a file is
                # worked out from the file, and anything else can't be checked
                current = _file_part_md5(
                    project_path, tree, ck_sources, part_readers
                )
                if current is not None and lock_md5 not in (None, current):
                    modified_inputs.append(dep_path)
                continue
            if _is_dir_md5(lock_md5):
                # Directory dep: trust object storage, otherwise assume current
                # if present in the tree. If we can observe neither, we can't
                # prove it changed -- don't flag stale (same rationale as the
                # unobservable file-dep case below).
                continue
            current = _resolve_current_dep_md5(project_path, tree, outs_index)
            if current is None:
                # The hub can't observe this dep: it's not in the git tree,
                # has no .dvc pointer, isn't another stage's out, and isn't in
                # object storage. This is normal for gitignored calkit
                # intermediates (e.g. cleaned notebooks, which calkit cleans
                # on the fly and never commits). We can't compute a current
                # hash, so we have no evidence it changed -- don't flag stale.
                continue
            if lock_md5 is not None and current != lock_md5:
                modified_inputs.append(dep_path)
        for params_file, locked_params in (
            lock_stage.get("params") or {}
        ).items():
            if not isinstance(locked_params, dict):
                continue
            if not tree.is_file(params_file):
                for key in locked_params:
                    modified_inputs.append(f"{params_file}:{key}")
                continue
            current_params = (
                _safe_yaml_load(tree.read_bytes(params_file)) or {}
            )
            for key, locked_val in locked_params.items():
                if _get_nested(current_params, key) != locked_val:
                    modified_inputs.append(f"{params_file}:{key}")
        # Outs marked ``cache: false`` in dvc.yaml are never pushed to object
        # storage and are often gitignored, so the hub can't observe them.
        # Their absence isn't evidence they're missing (calkit/DVC check the
        # workspace file, which the hub can't see), so don't flag stale --
        # same rationale as the unobservable-dep case above.
        cache_false_outs = _get_uncached_out_paths(yaml_stage)
        for out in lock_stage.get("outs") or []:
            out_path = out.get("path")
            lock_md5 = out.get("md5") or out.get("hash")
            if not out_path:
                continue
            # Where it is from the project root, for a stage with a wdir
            tree_path = posixpath.normpath(
                posixpath.join(str(stage_wdir or ""), out_path)
            )
            zip_stored = tree_path.rstrip("/") in zip_workspace_paths
            cache_false = out_path in cache_false_outs
            if _is_dir_md5(lock_md5):
                if presence.get(lock_md5, False) or zip_stored:
                    continue
                if not tree.exists(tree_path) and not cache_false:
                    missing_outputs.append(out_path)
                    missing_md5s.add(lock_md5)
                continue
            available_md5: str | None = None
            if tree.is_file(tree_path):
                available_md5 = _hash_tree_file(tree, tree_path)
            else:
                ptr = _read_dvc_pointer_md5(tree, tree_path)
                if ptr is not None:
                    available_md5 = ptr
            if available_md5 is None:
                if presence.get(lock_md5, False) or zip_stored or cache_false:
                    continue
                missing_outputs.append(out_path)
                if lock_md5:
                    missing_md5s.add(lock_md5)
            elif lock_md5 is not None and available_md5 != lock_md5:
                modified_outputs.append(out_path)
        # A dep or out declared in dvc.yaml since the last run has no locked
        # hash, so like DVC count it as changed even when every locked hash
        # still matches. One dropped from dvc.yaml is ignored, as DVC does.
        for key, modified in (
            ("deps", modified_inputs),
            ("outs", modified_outputs),
        ):
            locked = {
                item["path"].rstrip("/")
                for item in lock_stage.get(key) or []
                if isinstance(item, dict) and item.get("path")
            }
            added = _declared_paths(yaml_stage, key) - locked
            modified.extend(sorted(p for p in added if p not in modified))
        is_stale = bool(
            modified_command
            or modified_inputs
            or modified_outputs
            or missing_outputs
        )
        # A stage compiled with ``always_changed: true`` (calkit's
        # ``always_run``) re-executes every time by design, so its dependency
        # and output staleness is moot -- it always regenerates, and its
        # outputs are often ephemeral / not pushed to the hub. Always surface
        # it as ``always-run`` rather than letting a missing/changed output
        # flag it stale.
        always_changed = bool(
            isinstance(yaml_stage, dict) and yaml_stage.get("always_changed")
        )
        # A frozen stage (``dvc freeze``) is pinned: DVC won't re-run it even
        # when its deps change, so it's never stale -- surface it as frozen.
        frozen = bool(
            isinstance(yaml_stage, dict) and yaml_stage.get("frozen")
        )
        if frozen:
            status: StatusLiteral = "frozen"
        elif always_changed:
            status = "always-run"
        elif is_stale:
            status = "stale"
        else:
            status = "up-to-date"
        result[stage_name] = StageStatus(
            status=status,
            modified_command=modified_command,
            modified_inputs=modified_inputs,
            modified_outputs=modified_outputs,
            missing_outputs=missing_outputs,
        )
    result = fold_generated_stage_statuses(result)
    if cache_key is not None:
        _stage_status_cache_put(cache_key, (result, sorted(missing_md5s)))
    log_timing(
        cache_outcome,
        storage_s,
        md5s_checked=len(presence),
        md5s_missing=len(missing_md5s),
        stages=len(live_lock_stages),
    )
    return result


def find_frozen_tainted_stages(
    dvc_yaml: dict[str, Any],
    dvc_lock: dict[str, Any],
    stage_statuses: dict[str, StageStatus] | None = None,
) -> set[str]:
    """Stages that are frozen, plus everything downstream of one.

    A frozen stage (``dvc freeze``) is never stale, because DVC won't re-run
    it however much its inputs change -- which is precisely why its outputs
    can't be taken at face value, and why neither can anything computed from
    them. Staleness detection has nothing to say about either, so name them
    here and let callers decide what to do about it.

    Given ``stage_statuses``, a frozen stage whose command, deps, and outs
    still match ``dvc.lock`` is left out, since it's as current as if it
    weren't frozen, matching the CLI's ``frozen_tainted_stage_names``.

    Returns stage names as they're shown, e.g., an item's own stage as the
    item, matching the keys of ``compute_stage_statuses``.
    """
    lock_stages = dvc_lock.get("stages") or {}
    yaml_stages = dvc_yaml.get("stages") or {}
    live = calkit.pipeline.get_live_lock_stages(lock_stages, yaml_stages)

    def _paths(stage: dict, key: str) -> list[str]:
        out = []
        for item in stage.get(key) or []:
            path = item.get("path") if isinstance(item, dict) else None
            if path:
                out.append(path.rstrip("/"))
        return out

    # Who makes what, so a dep can be traced back to the stage that wrote it.
    producers: dict[str, set[str]] = {}
    for stage_name, lock_stage in live.items():
        for out_path in _paths(lock_stage, "outs"):
            producers.setdefault(out_path, set()).add(stage_name)
    # Consumers, keyed by the stage they consume from. A dep matches an out
    # either way around the directory: a stage writing ``figures`` feeds one
    # reading ``figures/x.png``, and one writing ``figures/x.png`` feeds one
    # reading the whole ``figures`` directory.
    consumers: dict[str, set[str]] = {}
    for stage_name, lock_stage in live.items():
        for dep_path in _paths(lock_stage, "deps"):
            for out_path, producing in producers.items():
                if (
                    out_path == dep_path
                    or dep_path.startswith(out_path + "/")
                    or out_path.startswith(dep_path + "/")
                ):
                    for producer in producing:
                        if producer != stage_name:
                            consumers.setdefault(producer, set()).add(
                                stage_name
                            )

    def _changed(stage_name: str) -> bool:
        if stage_statuses is None:
            return True
        status = stage_statuses.get(
            calkit.pipeline.get_shown_stage_name(stage_name)
        )
        # Outputs missing from storage aren't counted: that says they weren't
        # pushed, not that the stage's inputs moved.
        return status is None or bool(
            status.modified_command
            or status.modified_inputs
            or status.modified_outputs
        )

    tainted = {
        stage_name
        for stage_name in live
        if (yaml_stages.get(_get_base_stage_name(stage_name)) or {}).get(
            "frozen"
        )
        and _changed(stage_name)
    }
    queue = list(tainted)
    while queue:
        for consumer in consumers.get(queue.pop(), set()):
            if consumer not in tainted:
                tainted.add(consumer)
                queue.append(consumer)
    return {calkit.pipeline.get_shown_stage_name(n) for n in tainted}


# How far from up to date each status is
_STATUS_RANK = {
    "up-to-date": 0,
    "frozen": 1,
    "always-run": 1,
    "unknown": 2,
    "not-run": 3,
    "stale": 4,
}


def fold_generated_stage_statuses(
    statuses: dict[str, StageStatus],
) -> dict[str, StageStatus]:
    """Return stage statuses keyed as stages are shown, with an item's own
    stage as the item, and the one detecting a stage's inputs folded into
    it, so it's as out of date as the worst of them, for all their reasons.
    """
    folded: dict[str, StageStatus] = {}
    detected: list[tuple[str, StageStatus]] = []
    for name, status in statuses.items():
        parsed = calkit.pipeline.parse_generated_stage_name(name)
        if parsed is not None and parsed[1] is None:
            detected.append((parsed[0], status))
        else:
            folded[calkit.pipeline.get_shown_stage_name(name)] = status
    for stage_name, status in detected:
        # One detecting an iterated stage's inputs is for all its items
        targets = (
            [stage_name]
            if stage_name in folded
            else [n for n in folded if n.split("@")[0] == stage_name]
            or [stage_name]
        )
        for target in targets:
            own = folded.get(target)
            if own is None:
                folded[target] = status.model_copy(deep=True)
                continue
            # A frozen stage won't run however out of date the others are
            worse = own.status != "frozen" and _STATUS_RANK.get(
                status.status, 0
            ) > _STATUS_RANK.get(own.status, 0)
            folded[target] = StageStatus(
                status=status.status if worse else own.status,
                modified_command=own.modified_command
                or status.modified_command,
                **{
                    key: list(
                        dict.fromkeys(getattr(own, key) + getattr(status, key))
                    )
                    for key in (
                        "modified_inputs",
                        "modified_outputs",
                        "missing_outputs",
                    )
                },
            )
    return folded


def calc_overall_pipeline_status(
    stage_statuses: dict[str, StageStatus],
) -> OverallStatusLiteral:
    if not stage_statuses:
        return "unknown"
    statuses = {s.status for s in stage_statuses.values()}
    if "stale" in statuses or "not-run" in statuses:
        return "stale"
    # Always-run stages re-execute by design and frozen stages are pinned;
    # neither makes a pipeline stale.
    if statuses <= {"up-to-date", "always-run", "frozen"}:
        return "up-to-date"
    return "unknown"


_MERMAID_NODE_RE = re.compile(r'^\s*(node\d+)\["([^"]+)"\]\s*$')

_MERMAID_STYLES = {
    "stale": "fill:#8a6a00,stroke:#c9a227,color:#fff5cc",
    "not-run": "fill:#3a3a3a,stroke:#888,color:#ddd",
    "up-to-date": "fill:#1f5a1f,stroke:#3a8a3a,color:#d6f5d6",
    "always-run": "fill:#1a4f7a,stroke:#3a8fd6,color:#d6ecff",
    # Frozen stages are pinned, not stale -- a frosty gray-blue (ice).
    "frozen": "fill:#5e7d8a,stroke:#a9d7e8,color:#eaf7fc",
}


def color_mermaid_by_status(
    mermaid: str, stage_statuses: dict[str, StageStatus]
) -> str:
    """Append classDef/class lines to a Mermaid diagram that color each
    stage node by its status. Stages with ``unknown`` status are left
    uncolored.
    """
    if not mermaid or not stage_statuses:
        return mermaid
    # Collapse @-expanded matrix stages to their base, worst-status wins
    base_status: dict[str, str] = {}
    for name, info in stage_statuses.items():
        base = name.split("@")[0]
        prev = base_status.get(base)
        if prev is None or _STATUS_RANK.get(info.status, 0) > (
            _STATUS_RANK.get(prev, 0)
        ):
            base_status[base] = info.status
    buckets: dict[str, list[str]] = {
        "stale": [],
        "not-run": [],
        "up-to-date": [],
        "always-run": [],
        "frozen": [],
    }
    for line in mermaid.splitlines():
        m = _MERMAID_NODE_RE.match(line)
        if not m:
            continue
        node_id = m.group(1)
        # Labels are escaped as entity codes; see make_mermaid_diagram
        label = re.sub(r"#(\d+);", lambda e: chr(int(e.group(1))), m.group(2))
        status = base_status.get(label.split("@")[0])
        if status in buckets:
            buckets[status].append(node_id)
    extra: list[str] = []
    for status, nodes in buckets.items():
        if not nodes:
            continue
        extra.append(f"\tclassDef {status} {_MERMAID_STYLES[status]}")
        extra.append(f"\tclass {','.join(nodes)} {status}")
    if not extra:
        return mermaid
    return mermaid.rstrip() + "\n" + "\n".join(extra) + "\n"


def find_stage_for_path(
    path: str, dvc_lock: dict[str, Any], valid_stages: set[str] | None = None
) -> str | None:
    """Return the stage in ``dvc.lock`` that produces a path, as Calkit
    finds it on a user's machine, named as it's shown, e.g., an item's own
    stage as the item, as ``valid_stages`` are.
    """
    stage = calkit.pipeline.get_lock_stage_for_output(
        path,
        dvc_lock,
        valid_stages=None
        if valid_stages is None
        else {
            name
            for name in dvc_lock.get("stages") or {}
            if calkit.pipeline.get_shown_stage_name(name) in valid_stages
        },
    )
    if stage is None:
        return None
    shown_name: str = calkit.pipeline.get_shown_stage_name(str(stage))
    return shown_name


class PipelineAtRef(NamedTuple):
    """A project's pipeline at one ref, and what's stale in it."""

    dvc_yaml: dict[str, Any]
    dvc_lock: dict[str, Any]
    statuses: dict[str, StageStatus]
    frozen: set[str]


def pipeline_at_ref(
    repo: Any,
    ref: str | None,
    owner_name: str,
    project_name: str,
    storage_locations: list[ProjectStorage],
    project_path: str | None = None,
) -> PipelineAtRef:
    """Read the pipeline at a ref and work out each stage's status.

    Best-effort, so a project whose pipeline can't be read reports nothing
    rather than failing whatever asked.
    """
    dvc_yaml: dict[str, Any] = {}
    dvc_lock: dict[str, Any] = {}
    statuses: dict[str, StageStatus] = {}
    frozen: set[str] = set()
    try:
        tree = get_repo_tree_for_ref(repo, ref, path=project_path)
        if tree.is_file("dvc.lock"):
            dvc_lock = load_yaml_fast(tree.read_bytes("dvc.lock")) or {}
        if tree.is_file("dvc.yaml"):
            dvc_yaml = load_yaml_fast(tree.read_bytes("dvc.yaml")) or {}
        statuses = compute_stage_statuses(
            dvc_yaml=dvc_yaml,
            dvc_lock=dvc_lock,
            tree=tree,
            owner_name=owner_name,
            project_name=project_name,
            storage_locations=storage_locations,
            cache_token=resolve_commit_sha(repo, ref),
        )
        frozen = find_frozen_tainted_stages(dvc_yaml, dvc_lock, statuses)
    except Exception as e:
        logger.warning(f"Failed to compute pipeline status at {ref}: {e}")
    return PipelineAtRef(dvc_yaml, dvc_lock, statuses, frozen)

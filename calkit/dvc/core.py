"""Working with DVC."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import posixpath
import re
import sys
import threading
from collections.abc import Callable, Collection, Container, Iterator
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import dvc.repo
from configobj import ConfigObj
from dvc.utils.objects import cached_property
from dvc_objects.fs.base import ObjectFileSystem
from fsspec import Callback
from fsspec.callbacks import DEFAULT_CALLBACK

import calkit
from calkit.cli import warn
from calkit.config import get_app_name

if TYPE_CHECKING:
    import git

logger = logging.getLogger(__package__)
logger.setLevel(logging.INFO)

USE_CK_REMOTE_BY_DEFAULT = True
# Whether projects have what Calkit and DVC write staged in Git as it's
# written, e.g., dvc.lock and env locks, so they're committed together
AUTOSTAGE = True
# Size in MB of a file too large for Git
LARGE_MB = 50
# Where it's noted that data stays on this machine, so a push doesn't ask
DECLINED_STORAGE_PATH = os.path.join(
    calkit.core.LOCAL_DIR, "declined-dvc-storage"
)


class _FrozenStageWarningFilter(logging.Filter):
    """Drop DVC's "stage is frozen" warnings.

    DVC emits these for every frozen stage on every ``status``/``repro`` call
    ("... not going to be shown in the status output." and "... not going to
    be reproduced."). Frozen stages are pinned by design, so the warnings are
    noise — the substring shared by both variants is matched here.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        return "is frozen. Its dependencies are" not in record.getMessage()


class _StaleRWLockWarningFilter(logging.Filter):
    """Drop DVC's "auto removed it from the lock file" warnings.

    DVC records a read/write entry in its ``rwlock`` files while a command
    runs. Background pollers like ``calkit status --json -c pipeline`` (run by
    the VS Code extension) acquire read locks, and when such a process is
    killed mid-run its entries are left behind. The next DVC command notices
    the owning PID is gone and cleans them up, logging a WARNING per stale
    entry. That auto-recovery is expected and not actionable, so it's filtered.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        return "Auto removed it from the lock file" not in record.getMessage()


class _SubdirHeadDiffWarningFilter(logging.Filter):
    """Drop DVC's "does not contain a DVC repo" warning from data status.

    ``_diff_head_to_index`` (in ``dvc/repo/data.py``) switches to ``HEAD`` to
    diff it against the index, and for a project whose DVC repo lives in a
    subdirectory of a larger Git repo (an isolated subproject, e.g. one
    inside a ``calkit new subproject``), that switch spuriously raises
    ``NotDvcRepoError`` even on the commit that's currently checked out. DVC's
    own comment on the except block calls this "a bug in `repo.switch`", and
    treats it as harmless by falling back to an empty index either way.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        return "does not contain a DVC repo" not in record.getMessage()


_frozen_stage_warning_filter = _FrozenStageWarningFilter()
for _name in ("dvc.repo.reproduce", "dvc.repo.status"):
    logging.getLogger(_name).addFilter(_frozen_stage_warning_filter)
logging.getLogger("dvc.rwlock").addFilter(_StaleRWLockWarningFilter())
logging.getLogger("dvc.repo.data").addFilter(_SubdirHeadDiffWarningFilter())


def _tolerate_lock_release_failures() -> None:
    """Stop a failed lock *release* from failing a DVC command on Windows.

    ``zc.lockfile``, DVC's default repo-lock backend, locks a single byte of
    ``.dvc/tmp/lock`` with ``msvcrt.locking`` and unlocks it when closing the
    lock. On Windows that unlock intermittently fails while another process
    contends for the same lock, and zc.lockfile turns the ``OSError`` into
    ``LockError("Couldn't unlock ...")``, which escapes DVC as an "unexpected
    error" and fails a command that otherwise did nothing wrong---e.g. one of
    two concurrent ``calkit run`` processes reproducing separate stages.

    Ignoring it is safe, and strictly better than letting it propagate:
    ``zc.lockfile.SimpleLockFile.close`` unlocks *before* closing the file, so
    an unlock that raises also leaves the handle open with the byte still
    locked, holding the repo lock for the rest of the process. Once the
    exception is out of the way the handle is closed, and closing it releases
    the lock anyway.
    """
    import zc.lockfile  # type: ignore[import-untyped]

    original = zc.lockfile._unlock_file

    def unlock_file(file: Any) -> None:
        try:
            original(file)
        except (OSError, zc.lockfile.LockError) as e:
            logger.warning(f"Ignoring failure to release DVC lock: {e}")

    zc.lockfile._unlock_file = unlock_file


if sys.platform == "win32":
    _tolerate_lock_release_failures()


def _hash_dirs_inside_nested_repos() -> None:
    """Make DVC hash directories that live inside nested DVC repos.

    DVC's ``DvcIgnoreFilter`` prunes nested DVC repos (e.g. isolated
    subprojects) when walking, so the parent never indexes a subproject's
    ``dvc.yaml`` and ``.dvc`` files as its own. The same walk hashes directory
    deps and outs, though, and the subrepo check is order-dependent:
    ``_get_trie_pattern`` hands the starting directory's ``dnames`` to every
    ancestor it visits, so a walk that starts inside the nested repo never
    registers it, while the root-level index walk does. Whichever touches the
    ignore trie first wins for the rest of the process. In practice a parent
    stage depending on a directory inside an isolated subproject hashes it as
    *empty* on ``status`` but not always on ``repro``, so ``dvc.lock`` and
    ``dvc status`` disagree and the stage is forever stale (or, worse, changes
    in the subproject go unnoticed).

    A walk that starts at or below a nested repo can only be a caller hashing
    that path (the index walk always starts at the repo root), and the caller
    named the path deliberately, so its contents must be hashed. Such walks
    are routed through DVC's ``ignore_subrepos=False`` trie, which is built
    separately, is deterministic, and still honors every ``.dvcignore`` on
    the way down, including the nested repo's own.
    """
    from dvc.ignore import DvcIgnoreFilter
    from dvc.repo import Repo

    original_walk = DvcIgnoreFilter.walk

    def in_nested_repo(dvcignore: Any, path: str) -> bool:
        fs = dvcignore.fs
        root_dir = dvcignore.root_dir
        current = fs.abspath(path)
        if not fs.isin(current, root_dir):
            return False
        while current != root_dir:
            if fs.exists(fs.join(current, Repo.DVC_DIR)):
                return True
            parent = fs.parent(current)
            if parent == current:
                return False
            current = parent
        return False

    def walk(self: Any, fs: Any, path: str, **kwargs: Any) -> Any:
        if "ignore_subrepos" not in kwargs and in_nested_repo(self, path):
            kwargs["ignore_subrepos"] = False
        return original_walk(self, fs, path, **kwargs)

    DvcIgnoreFilter.walk = walk


_hash_dirs_inside_nested_repos()


def _tolerate_purged_rwlock_entries() -> None:
    """Stop a process's purged rwlock entries from failing its stage.

    DVC records each running stage's paths in ``.dvc/tmp/rwlock`` with the
    holder's PID, and any DVC process that can't see that PID, e.g., one on
    another login node or in a container sharing the project directory,
    removes the entries as left by a killed process. When the stage finishes,
    DVC's release then fails a bare ``assert`` on its missing entries, so a
    stage whose command succeeded is reported as "failed to reproduce" with
    an empty message and its lock entry is never written. Releasing is all
    that's left to do at that point, so entries already gone are skipped.
    """
    import dvc.rwlock
    from dvc.utils import relpath

    def warn_purged(urls: list[str]) -> None:
        if urls:
            logger.warning(
                "Another process, e.g., on another machine, removed DVC's "
                f"lock on {', '.join(repr(relpath(u)) for u in urls)} while "
                "it was in use"
            )

    def release_write(lock: dict, info: dict, changes: list[str]) -> None:
        purged = []
        for url in changes:
            if lock.get("write", {}).get(url) != info:
                purged.append(url)
                continue
            del lock["write"][url]
            if not lock["write"]:
                del lock["write"]
        warn_purged(purged)

    def release_read(lock: dict, info: dict, changes: list[str]) -> None:
        purged = []
        for url in changes:
            readers = lock.get("read", {}).get(url, [])
            if info not in readers:
                purged.append(url)
                continue
            readers.remove(info)
            if not readers:
                del lock["read"][url]
            if not lock["read"]:
                del lock["read"]
        warn_purged(purged)

    dvc.rwlock._release_write = release_write
    dvc.rwlock._release_read = release_read


_tolerate_purged_rwlock_entries()


# Default seconds to wait for DVC's repo-level lock during a pipeline run.
#
# DVC's own default is only 3 seconds (``dvc.lock.DEFAULT_TIMEOUT``), after
# which it raises "Unable to acquire lock". That is far too short whenever
# more than one DVC process briefly touches the same repo: a background
# ``calkit status`` poller (e.g. the VS Code extension), a stage whose command
# is itself ``calkit run``, or DVC's own per-stage *re-lock* (DVC releases the
# repo lock while a stage command runs---see ``dvc.stage.run.unlocked_repo``---
# and re-acquires it the instant the command finishes, which collides with any
# poller that grabbed it meanwhile). The lock is only ever held for short,
# bounded operations, so waiting generously lets these resolve instead of
# failing the run. It stays bounded (rather than waiting forever, as DVC's
# ``--wait-for-lock`` does) so a genuinely stale lock---e.g. a ``hardlink_lock``
# left behind by a crashed process on an NFS share, common on HPC clusters---is
# still surfaced as an error the user can act on.
DEFAULT_RUN_LOCK_TIMEOUT = 120.0
# The reason ``skip_stages`` gets for a stage skipped by name, e.g., with
# ``calkit run --skip``, rather than because it can't run here
SKIP_REQUESTED = "skipped as requested"


@contextlib.contextmanager
def dvc_lock_timeout(seconds: float):
    """Temporarily raise DVC's repo-lock acquisition timeout.

    Patches ``dvc.lock.DEFAULT_TIMEOUT`` for the duration. Both lock backends
    (``Lock`` via ``zc.lockfile`` and ``HardlinkLock`` via ``flufl.lock``) read
    that module global at acquisition time---including DVC's internal per-stage
    re-lock---so this covers every repo-lock acquisition made while the context
    is active without having to thread a flag through DVC. Never lowers the
    timeout, so a more generous outer context is preserved.
    """
    import dvc.lock

    previous = dvc.lock.DEFAULT_TIMEOUT
    if seconds > previous:
        dvc.lock.DEFAULT_TIMEOUT = seconds
    try:
        yield
    finally:
        dvc.lock.DEFAULT_TIMEOUT = previous


@contextlib.contextmanager
def skip_stages(
    reasons: dict[str, str], skipped: dict[str, str] | None = None
) -> Iterator[None]:
    """Skip these stages in ``dvc repro`` while active, keeping their outputs.

    Keyed by Calkit stage name, which also covers the ``<name>@<item>``
    stages DVC makes from an iterated one and the stages generated from
    one, e.g., a LaTeX stage's diffs, or the one finding its inputs. Only
    stages in the root ``dvc.yaml``
    match, so a subproject's stage of the same name isn't skipped. A
    skipped stage is frozen, so its own inputs aren't reproduced on its
    account, and isn't run or recorded in ``dvc.lock``, so it stays out of
    date rather than looking current. Each skipped stage that was out of
    date is added to ``skipped`` with its reason, including one that only
    went out of date when a stage it depends on ran after it was visited,
    since a frozen stage has no edges to order it after them.

    Any other stage about to run without an input a skipped one makes is
    skipped too, since DVC would delete its outputs and then fail. Most are
    in ``reasons`` already, but not all inputs are known until now, e.g.,
    those only DVC's stages have, those detected during the run, or a file
    in a folder that's there without it.
    """
    from dvc.stage import Stage
    from dvc.stage.loader import StageLoader

    import calkit.pipeline

    def reason_for(stage: Any) -> str | None:
        name = getattr(stage, "name", None)
        dvcfile = getattr(stage, "dvcfile", None)
        if not name or dvcfile is None:
            return None
        if os.path.normpath(os.path.relpath(dvcfile.path)) != "dvc.yaml":
            return None
        reason = None
        for reason_name in (
            name,
            calkit.pipeline.get_shown_stage_name(name),
            calkit.pipeline.get_calkit_stage_name(name),
        ):
            reason = reason or reasons.get(reason_name)
        if reason is None:
            # A stage Calkit generated from another says which one
            match = re.match(
                r"Automatically generated from the '([^']+)' stage",
                getattr(stage, "desc", None) or "",
            )
            if match:
                reason = reasons.get(match.group(1))
        return reason

    original_load = StageLoader.__dict__["load_stage"]
    original_reproduce = Stage.reproduce
    # Visited while up to date, so checked again whenever a stage runs,
    # while DVC holds the repo lock that checking needs
    unchanged: list[tuple[Any, bool]] = []
    # What skipped stages make, with their names
    skipped_outs: dict[str, str] = {}

    def add_outs(stage: Any) -> None:
        for out in stage.outs:
            if out.protocol == "local":
                skipped_outs[Path(out.fs_path).as_posix()] = (
                    calkit.pipeline.get_shown_stage_name(stage.addressing)
                )

    def find_lost_input(stage: Any) -> str | None:
        """Why a stage can't run, if it lacks something a skipped one
        makes."""
        for dep in stage.deps:
            if dep.protocol != "local" or dep.exists:
                continue
            path = Path(dep.fs_path).as_posix()
            for out, upstream in skipped_outs.items():
                # It, a folder it's in, or something in it
                if f"{path}/".startswith(f"{out}/") or out.startswith(
                    f"{path}/"
                ):
                    return (
                        f"it needs '{dep}' from stage '{upstream}', which is "
                        "skipped and hasn't made it; if it was made "
                        "elsewhere, 'calkit pull' gets it"
                    )
        return None

    def is_stale(stage: Any, **kwargs: Any) -> bool:
        # Frozen stages never report changed deps, so ask without it
        stage.frozen = False
        try:
            return bool(
                kwargs.get("force")
                or stage.changed(
                    kwargs.get("allow_missing", False), kwargs.get("upstream")
                )
            )
        finally:
            stage.frozen = True

    def load_stage(cls: Any, *args: Any, **kwargs: Any) -> Any:
        stage = original_load.__func__(cls, *args, **kwargs)
        if reason_for(stage) is not None:
            stage.frozen = True
            add_outs(stage)
        return stage

    def reproduce(self: Any, *args: Any, **kwargs: Any) -> Any:
        reason = reason_for(self)
        # With --pull, DVC gets what it can itself
        if reason is None and not kwargs.get("pull"):
            lost_reason = find_lost_input(self)
            if lost_reason is not None and (
                kwargs.get("force")
                or self.changed(
                    kwargs.get("allow_missing", False), kwargs.get("upstream")
                )
            ):
                logging.getLogger("dvc").info(
                    "Stage '%s' can't run on this machine, skipping: %s",
                    self.addressing,
                    lost_reason,
                )
                if skipped is not None:
                    skipped[self.addressing] = lost_reason
                add_outs(self)
                return None
        if reason is None:
            result = original_reproduce(self, *args, **kwargs)
            if result is not None and skipped is not None:
                for stage, allow_missing in list(unchanged):
                    if is_stale(stage, allow_missing=allow_missing):
                        skipped[stage.addressing] = reason_for(stage) or ""
                        unchanged.remove((stage, allow_missing))
            return result
        if not is_stale(self, **kwargs):
            logging.getLogger("dvc").info(
                "Stage '%s' didn't change, skipping", self.addressing
            )
            unchanged.append((self, kwargs.get("allow_missing", False)))
            return None
        if reason == SKIP_REQUESTED:
            logging.getLogger("dvc").info(
                "Stage '%s' is out of date, skipping as requested",
                self.addressing,
            )
        else:
            logging.getLogger("dvc").info(
                "Stage '%s' can't run on this machine, skipping: %s",
                self.addressing,
                reason,
            )
        if skipped is not None:
            skipped[self.addressing] = reason
        return None

    if not reasons:
        yield
        return
    setattr(StageLoader, "load_stage", classmethod(load_stage))
    setattr(Stage, "reproduce", reproduce)
    try:
        yield
    finally:
        setattr(StageLoader, "load_stage", original_load)
        setattr(Stage, "reproduce", original_reproduce)


@contextlib.contextmanager
def thaw_stages(names: set[str], force_only: bool = False) -> Iterator[None]:
    """Run these frozen stages in ``dvc repro`` while active.

    Keyed by Calkit stage name, which also covers the ``<name>@<item>``
    stages DVC makes from an iterated one. Only stages in the root
    ``dvc.yaml`` match. DVC never runs a frozen stage, even forced, so this
    is how one named outright with ``--force`` runs, e.g., to retrain a
    model whose committed weights are otherwise left alone.

    With ``force_only``, a forced run forces only these stages, and the
    stages upstream of them run only if they're out of date, as they would
    for an unfrozen stage that is. DVC otherwise forces every stage in the
    plan, which thawing one brings its upstream stages into, e.g.,
    regenerating the data a model is trained on.
    """
    import dvc.repo.reproduce
    from dvc.stage.loader import StageLoader

    import calkit.pipeline

    original_load = StageLoader.__dict__["load_stage"]

    def load_stage(cls: Any, *args: Any, **kwargs: Any) -> Any:
        stage = original_load.__func__(cls, *args, **kwargs)
        name = getattr(stage, "name", None) or ""
        dvcfile = getattr(stage, "dvcfile", None)
        if (
            calkit.pipeline.get_calkit_stage_name(name) in names
            and dvcfile is not None
            and os.path.normpath(os.path.relpath(dvcfile.path)) == "dvc.yaml"
        ):
            stage.frozen = False
        return stage

    original_reproduce = dvc.repo.reproduce._reproduce

    def reproduce(stages: Any, *args: Any, **kwargs: Any) -> Any:
        repro_fn = kwargs.pop("repro_fn", dvc.repo.reproduce._reproduce_stage)

        def repro_thawed_only(stage: Any, **stage_kwargs: Any) -> Any:
            name = getattr(stage, "name", None) or ""
            if calkit.pipeline.get_calkit_stage_name(name) not in names:
                stage_kwargs["force"] = False
            return repro_fn(stage, **stage_kwargs)

        return original_reproduce(
            stages, *args, repro_fn=repro_thawed_only, **kwargs
        )

    if not names:
        yield
        return
    setattr(StageLoader, "load_stage", classmethod(load_stage))
    if force_only:
        setattr(dvc.repo.reproduce, "_reproduce", reproduce)
    try:
        yield
    finally:
        setattr(StageLoader, "load_stage", original_load)
        setattr(dvc.repo.reproduce, "_reproduce", original_reproduce)


@contextlib.contextmanager
def force_stages(names: Collection[str]) -> Iterator[None]:
    """Run these stages in ``dvc repro`` while active, as ``--force`` would,
    without forcing the rest.

    Keyed by the names DVC runs them under, e.g., ``stage@item``, or for a
    subproject's, ``sub/dvc.yaml:stage``. That's how a stage out of date for
    a reason DVC can't see, e.g., a run with an app version its requirements
    no longer allow, runs. Forced, its command runs rather than DVC restoring its
    outputs from the run cache, since inputs and command are unchanged.
    """
    from dvc.stage import Stage

    original_reproduce = Stage.reproduce

    def reproduce(self: Any, *args: Any, **kwargs: Any) -> Any:
        if getattr(self, "name", None) and self.addressing in names:
            kwargs["force"] = True
        return original_reproduce(self, *args, **kwargs)

    if not names:
        yield
        return
    setattr(Stage, "reproduce", reproduce)
    try:
        yield
    finally:
        setattr(Stage, "reproduce", original_reproduce)


_memoized_hashes_lock = threading.RLock()


@contextlib.contextmanager
def memoized_hashes() -> Iterator[None]:
    """Hash each output or dependency path only once while active.

    DVC hashes a directory again for every stage that depends on it, walking
    every file each time, so a dataset that feeds twenty stages is walked
    twenty times by one ``status``. Its ``data_status`` then walks the outputs
    once more, for nothing but their directory hashes unless asked for a
    granular status. Nothing on disk changes during a status check, so the
    first answer stands for the rest.
    """
    import importlib

    import dvc.repo.data
    import dvc.repo.index
    from dvc.output import Output

    # By name, since dvc_data.index exports a build function that shadows it
    index_build: Any = importlib.import_module("dvc_data.index.build")

    # The patches are process-wide, so threads take turns rather than
    # capturing and restoring each other's
    with _memoized_hashes_lock:
        original_get_hash_meta = Output._get_hash_meta
        original_diff = dvc.repo.data._diff_index_to_wtree
        original_build_index = dvc.repo.index.build_data_index
        original_build_entries = index_build.build_entries
        memo: dict[tuple, Any] = {}
        # Local directories already hashed, as (meta, hash_info) by repo,
        # path, and hash name, and whether the walk in progress only needs
        # those
        dirs: dict[tuple[int | None, str, str], Any] = {}
        shallow = False
        walking: int | None = None
        skipped: dict[str, Any] = {}

        def _get_hash_meta(self: Any) -> Any:
            key = (
                id(self.repo),
                self.fs.protocol,
                self.fs_path,
                self.hash_name,
                self.use_cache,
            )
            if key not in memo:
                memo[key] = original_get_hash_meta(self)
                meta, hash_info = memo[key]
                if (
                    self.fs.protocol == "local"
                    and hash_info
                    and hash_info.isdir
                ):
                    dirs[(id(self.repo), self.fs_path, self.hash_name)] = memo[
                        key
                    ]
            return memo[key]

        def _diff_index_to_wtree(*args: Any, **kwargs: Any) -> Any:
            nonlocal shallow
            shallow = not kwargs.get("granular", False)
            try:
                return original_diff(*args, **kwargs)
            finally:
                shallow = False

        def build_entries(
            path: str, fs: Any, *args: Any, **kwargs: Any
        ) -> Any:
            key = (walking, path, kwargs.get("hash_name", "md5"))
            if key in dirs:
                skipped[path] = dirs[key]
                return iter(())
            return original_build_entries(path, fs, *args, **kwargs)

        def build_data_index(
            index: Any, path: str, fs: Any, *args: Any, **kwargs: Any
        ) -> Any:
            nonlocal walking
            if not (shallow and kwargs.get("compute_hash")):
                return original_build_index(index, path, fs, *args, **kwargs)
            walking = id(index.repo)
            skipped.clear()
            try:
                data = original_build_index(index, path, fs, *args, **kwargs)
            finally:
                walking = None
            # Outputs whose walk was skipped get the hashes already computed
            # rather than those of their now-empty listing
            for dir_path, (meta, hash_info) in skipped.items():
                entry = data.get(fs.relparts(dir_path, path))
                if entry is not None:
                    entry.meta = meta
                    entry.hash_info = hash_info
            return data

        Output._get_hash_meta = _get_hash_meta
        dvc.repo.data._diff_index_to_wtree = _diff_index_to_wtree
        dvc.repo.index.build_data_index = build_data_index
        index_build.build_entries = build_entries
        try:
            yield
        finally:
            Output._get_hash_meta = original_get_hash_meta
            dvc.repo.data._diff_index_to_wtree = original_diff
            dvc.repo.index.build_data_index = original_build_index
            index_build.build_entries = original_build_entries


class CalkitDVCFileSystem(ObjectFileSystem):
    """DVC-facing filesystem wrapper for the ``ck://`` scheme."""

    protocol = "ck"

    @classmethod
    def _strip_protocol(cls, path: str) -> str:
        prefix = f"{cls.protocol}://"
        if path.startswith(prefix):
            return path[len(prefix) :]
        return path

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Cache for batch operation results in the DVC wrapper
        # Format: {path: {'info': {...}, 'content': bytes, 'exists': bool}}
        self._cache: dict[str, dict[str, Any]] = {}

    @cached_property
    def fs(self):
        from calkit.fs import CalkitFileSystem

        # Pass endpointurl from DVC config to CalkitFileSystem
        kwargs = {}
        if "endpointurl" in self.config:
            kwargs["endpoint_url"] = self.config["endpointurl"]
        fs = CalkitFileSystem(**kwargs)

        # DVC may call `self.fs.info(...)` directly, bypassing this wrapper's
        # `info()` method. Wrap low-level info calls so cache ownership stays
        # in CalkitDVCFileSystem.
        orig_info = fs.info

        def cached_info(path: str, **inner_kwargs):
            if path in self._cache and "info" in self._cache[path]:
                return self._cache[path]["info"]
            info = orig_info(path, **inner_kwargs)
            if path not in self._cache:
                self._cache[path] = {}
            self._cache[path]["info"] = info
            return info

        fs.info = cached_info  # type: ignore[method-assign]
        return fs

    def _info_many(self, paths: list[str], **kwargs: Any) -> dict:
        # Only a .dir is read once it's found, so any other object's content
        # would be downloaded just to say it exists
        dirs = [p for p in paths if p.endswith(".dir")]
        others = [p for p in paths if not p.endswith(".dir")]
        infos = self.fs.info_many(dirs, **kwargs) if dirs else {}
        if others:
            infos |= self.fs.info_many(others, content=False, **kwargs)
        return infos

    def _extract_owner_project(self) -> tuple[str, str] | None:
        """Extract owner and project from the path_info."""
        try:
            # path_info is an ObjectPath with a path attribute like
            # "owner/project"
            path = self.path_info.path  # type: ignore
            parts = path.split("/", 1)
            if len(parts) >= 2:
                return parts[0], parts[1]
        except Exception:
            pass
        return None

    def find(self, path, **kwargs):
        """Override find to optimize DVC hex-prefixed searches.

        DVC often passes lists of 256+ hex-prefixed paths
        (files/md5/00 through /ff).
        Instead of searching each individually, we find the common parent and
        search once.
        """
        # Handle list of paths - find common parent and search once
        if isinstance(path, list) and len(path) > 1:
            # Strip trailing slashes and split into parts
            paths = [p.rstrip("/") for p in path]
            parts_list = [p.split("/") for p in paths]
            # Find the deepest common parent directory
            common_parts = []
            min_len = min(len(p) for p in parts_list)
            for i in range(min_len):
                if all(parts[i] == parts_list[0][i] for parts in parts_list):
                    common_parts.append(parts_list[0][i])
                else:
                    break
            # Only optimize if we have a common md5 ancestor with reasonable
            # depth
            # (prevents going too shallow like just 'files')
            if len(common_parts) >= 3 and "md5" in common_parts:
                # Add trailing slash to indicate it's a directory, not a file
                parent = "/".join(common_parts) + "/"
                return super().find(parent, **kwargs)
        # Single path -- pass through to parent
        return super().find(path, **kwargs)

    def info(
        self,
        path,
        callback: Callback = DEFAULT_CALLBACK,
        batch_size=None,
        return_exceptions=False,
        **kwargs,
    ):
        if isinstance(path, list) and hasattr(self.fs, "info_many"):
            # Separate cached vs uncached paths
            uncached_paths = []
            for p in path:
                cached_entry = self._cache.get(p, {})
                # Skip if we have info OR if we know it doesn't exist
                if (
                    "info" not in cached_entry
                    and cached_entry.get("exists") is not False
                ):
                    uncached_paths.append(p)
            # Only fetch info for uncached paths
            if uncached_paths:
                infos = self._info_many(uncached_paths, **kwargs)
                # Cache the newly fetched info
                for p in uncached_paths:
                    exists = p in infos and isinstance(infos[p], dict)
                    if p not in self._cache:
                        self._cache[p] = {}
                    self._cache[p]["exists"] = exists
                    if exists:
                        self._cache[p]["info"] = infos[p]
            # Build result list from cache, raising FileNotFoundError for
            # missing
            result = []
            for p in path:
                cached_entry = self._cache.get(p, {})
                if "info" in cached_entry:
                    result.append(cached_entry["info"])
                else:
                    # We know it doesn't exist (either from cache or fresh fetch)
                    error = FileNotFoundError(p)
                    if return_exceptions:
                        result.append(error)
                    else:
                        raise error
            return result
        if not isinstance(path, str):
            return super().info(
                path,
                callback=callback,
                batch_size=batch_size,
                return_exceptions=return_exceptions,
                **kwargs,
            )
        # Check cache for single path
        if path in self._cache and "info" in self._cache[path]:
            return self._cache[path]["info"]
        # Call underlying fs.info and cache the result
        info = self.fs.info(path, **kwargs)
        if path not in self._cache:
            self._cache[path] = {}
        self._cache[path]["info"] = info
        return info

    def exists(
        self,
        path,
        callback: Callback = DEFAULT_CALLBACK,
        batch_size=None,
        **kwargs,
    ):
        if isinstance(path, list) and hasattr(self.fs, "info_many"):
            # Separate cached vs uncached paths
            uncached_paths = []
            for p in path:
                if p not in self._cache or "exists" not in self._cache[p]:
                    uncached_paths.append(p)
            # Only fetch info for uncached paths
            # Use info_many to get and cache both info and existence
            if uncached_paths:
                infos = self._info_many(uncached_paths, **kwargs)
                for p in uncached_paths:
                    exists = p in infos and isinstance(infos[p], dict)
                    if p not in self._cache:
                        self._cache[p] = {}
                    self._cache[p]["exists"] = exists
                    if exists:
                        self._cache[p]["info"] = infos[p]
            # Build result list from cache
            results = []
            for p in path:
                cached_entry = self._cache.get(p, {})
                results.append(cached_entry.get("exists", False))
            return results
        # Check cache for single path
        if path in self._cache and "exists" in self._cache[path]:
            return self._cache[path]["exists"]
        return super().exists(path, callback=callback, batch_size=batch_size)


def register_ck_scheme() -> None:
    """Register ``ck://`` support in DVC runtime schema and FS registry."""
    from dvc.config_schema import REMOTE_COMMON, REMOTE_SCHEMAS, SCHEMA, ByUrl
    from dvc_objects.fs import known_implementations

    # Include endpointurl for multi-backend support
    ck_schema = {**REMOTE_COMMON, "endpointurl": str}
    REMOTE_SCHEMAS.setdefault("ck", ck_schema)
    SCHEMA["remote"] = {str: ByUrl(REMOTE_SCHEMAS)}
    known_implementations["ck"] = {
        "class": "calkit.dvc.CalkitDVCFileSystem",
        "err": "ck is supported, but requires calkit-python to be installed",
    }


def run_dvc_cli(argv: list[str] | None = None) -> int:
    """Run DVC CLI with ``ck://`` scheme pre-registered.

    The help DVC adds to its errors, which points to DVC's support and docs
    rather than Calkit's, is left out, but not the errors themselves.
    """
    import logging

    import dvc.cli
    from dvc.cli import main as dvc_main

    def log_unknown_exceptions() -> None:
        dvc.cli.logger.exception("unexpected error")

    class DropLinks(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            args = record.args
            if (
                isinstance(record.msg, str)
                and isinstance(args, tuple)
                and record.msg.startswith(
                    "%s\nLearn more about configuration settings"
                )
            ):
                record.msg, record.args = "%s", args[:1]
            return True

    register_ck_scheme()
    ensure_writable_site_cache()
    dvc.cli._log_unknown_exceptions = log_unknown_exceptions
    links = DropLinks()
    dvc.cli.logger.addFilter(links)
    try:
        return dvc_main(argv)
    finally:
        dvc.cli.logger.removeFilter(links)


def ensure_writable_site_cache() -> None:
    """Point DVC at a per-user site cache if the shared one isn't writable.

    On Linux, DVC keeps per-repo state in ``/var/tmp/dvc``, which every user
    on a machine shares, so on, e.g., an HPC login node, another user can
    own it and DVC fails to open any repo. The fallback goes in the
    environment, so DVC subprocesses use it too.
    """
    import dvc.dirs

    if os.environ.get("DVC_SITE_CACHE_DIR"):
        return
    # DVC creates whatever is missing, so check the deepest part that exists
    path = os.path.join(dvc.dirs.site_cache_dir(), "repo")
    while not os.path.exists(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)
    if os.access(path, os.W_OK | os.X_OK):
        return
    cache_home = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache"
    )
    os.environ["DVC_SITE_CACHE_DIR"] = os.path.join(cache_home, "dvc", "site")


@contextlib.contextmanager
def hide_progress_bars() -> Iterator[None]:
    """Hide DVC's progress bars, e.g., since each would be printed above a
    spinner."""
    # They're shown only if this is at or below their level
    progress_logger = logging.getLogger("dvc.progress")
    previous = progress_logger.level
    progress_logger.setLevel(logging.CRITICAL + 1)
    try:
        yield
    finally:
        progress_logger.setLevel(previous)


def get_dvc_repo(wdir: str | None = None) -> dvc.repo.Repo:
    """Return a DVC repo with ``ck://`` scheme support registered."""
    register_ck_scheme()
    ensure_writable_site_cache()
    return dvc.repo.Repo(wdir)


def commit_path(
    dvc_repo: dvc.repo.Repo,
    path: str,
    allow_missing: bool = True,
    outs_only: bool = False,
) -> None:
    """Commit a path to DVC, skipping the run cache.

    This is like ``dvc_repo.commit(path, force=True)``, except stages are not
    saved to the run cache, since doing so requires hashing all of their
    dependencies, which will fail if any are missing from the workspace, e.g.,
    if their data has never been pulled.

    With ``outs_only``, dependencies keep their recorded hashes, so a stage
    that was out of date stays that way.
    """
    with dvc.repo.lock_repo(dvc_repo):
        groups = groupby(
            dvc_repo.stage.collect_granular(path),
            key=lambda info: info.stage.dvcfile,
        )
        for dvcfile, stages_info_group in groups:
            to_dump = []
            for stage_info in stages_info_group:
                stage = stage_info.stage
                if outs_only:
                    stage.save_outs(allow_missing=allow_missing)
                else:
                    stage.save(allow_missing=allow_missing, run_cache=False)
                stage.commit(
                    filter_info=stage_info.filter_info,
                    allow_missing=allow_missing,
                )
                to_dump.append(stage)
            dvcfile.dump_stages(to_dump, update_pipeline=False)


def ensure_dvc_lock_not_ignored(wdir: str | None = None) -> bool:
    """Ensure ``dvc.lock`` is not Git-ignored.

    DVC raises ``FileIsGitIgnored`` when ``dvc.lock`` is excluded by Git, which
    breaks ``dvc status`` and pipeline runs. This un-ignores it (editing the
    relevant ``.gitignore`` as needed) so those operations keep working.

    Returns True if a ``.gitignore`` was modified.
    """
    import calkit.git

    lock_path = os.path.join(wdir, "dvc.lock") if wdir else "dvc.lock"
    try:
        repo = calkit.git.get_repo(wdir)
    except Exception:
        return False
    return bool(calkit.git.ensure_path_is_not_ignored(repo, path=lock_path))


def get_running_pipeline_processes(wdir: str | None = None) -> list[dict]:
    """Return live processes holding DVC's read/write lock.

    While ``dvc repro`` runs a stage, DVC records the owning process in its
    ``rwlock`` file (under ``.dvc/tmp/rwlock``); this is the same lock that
    makes ``dvc status`` fail with a ``LockError`` mid-run. Each returned item
    is ``{"pid": int, "cmd": str}``. Entries are dropped unless the recorded
    PID is still running *the recorded command* (see
    :func:`_rwlock_holder_is_live`), so neither dead PIDs nor reused ones are
    reported. So is a process that only reads, unless its command is one
    that runs stages (see :func:`_rwlock_holder_runs_stages`): DVC takes
    read locks to check status too, so another ``calkit status``, e.g., an
    editor's, would otherwise be reported as a run. An empty list means no
    pipeline run is currently in progress.
    """

    def is_in_project(path: str) -> bool:
        # Only this project's run, not another one sharing the repo's lock
        path = os.path.normcase(os.path.abspath(os.path.join(root, path)))
        try:
            return os.path.commonpath([project_dir, path]) == project_dir
        except ValueError:
            # On another drive
            return False

    project_dir = os.path.normcase(os.path.abspath(wdir or "."))
    # A project in a subdirectory of a DVC repo shares the repo's lock
    root = project_dir
    while not os.path.isdir(os.path.join(root, ".dvc")):
        parent = os.path.dirname(root)
        if parent == root:
            return []
        root = parent
    rwlock_path = os.path.join(root, ".dvc", "tmp", "rwlock")
    if not os.path.isfile(rwlock_path):
        return []
    try:
        with open(rwlock_path) as f:
            lock = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    # The rwlock format is
    # {"write": {path: {pid, cmd}}, "read": {path: [{pid, cmd}]}}
    by_pid: dict[int, str] = {}
    writers: set[int] = set()
    for path, info in lock.get("write", {}).items():
        if isinstance(info, dict) and "pid" in info and is_in_project(path):
            by_pid[info["pid"]] = info.get("cmd", "")
            writers.add(info["pid"])
    for path, infos in lock.get("read", {}).items():
        if not is_in_project(path):
            continue
        for info in infos or []:
            if isinstance(info, dict) and "pid" in info:
                by_pid[info["pid"]] = info.get("cmd", "")
    result = []
    for pid, cmd in by_pid.items():
        if pid not in writers and not _rwlock_holder_runs_stages(cmd):
            continue
        if _rwlock_holder_is_live(pid, cmd):
            result.append({"pid": pid, "cmd": cmd})
    return result


def _rwlock_holder_runs_stages(recorded_cmd: str) -> bool:
    """Whether an rwlock entry's command is one that runs pipeline stages.

    A run holds only read locks between stages, and so does anything that
    checks status, so the two are told apart by the subcommand DVC recorded:
    ``calkit run`` or ``calkit xr``, or ``dvc repro`` or ``dvc exp``,
    including through ``calkit dvc``.
    """
    tokens = recorded_cmd.split()[1:]
    while tokens:
        token = tokens.pop(0)
        if token in ("-C", "--directory", "--use-version", "--cd"):
            # Calkit's and DVC's options that come before the command and
            # take a value, e.g., the directory to run in
            tokens = tokens[1:]
        elif token.startswith("-") or token == "dvc":
            continue
        else:
            return token in ("run", "xr", "repro", "exp", "experiments")
    return False


def _rwlock_holder_is_live(pid: int, recorded_cmd: str) -> bool:
    """Whether ``pid`` is still the process that recorded an rwlock entry.

    DVC marks an rwlock entry stale only when its PID no longer exists, but the
    OS reuses PIDs: a finished or killed run can leave an entry whose PID later
    belongs to an unrelated process. Checking liveness alone then misreports a
    pipeline as still running---the reported "Run in progress (PID ...)" with an
    ever-growing elapsed time from a stale run log, which only clears once the
    reused PID happens to exit (hence "works on the second retry").

    DVC records the holder's ``" ".join(sys.argv)`` as the entry's command, so
    confirm the live process still carries those arguments. The interpreter
    path and launch form (``-m calkit`` vs the ``calkit`` script) differ
    between what DVC recorded and what ``psutil`` reports, so compare the
    arguments after ``argv[0]`` (the meaningful subcommand and its args), which
    match for the genuine holder and differ for a reused PID.
    """
    import psutil  # Always available as a DVC dependency

    try:
        cmdline = psutil.Process(pid).cmdline()
    except Exception:
        # No such process, or we can't introspect it: treat as not running.
        return False
    tail = recorded_cmd.split()[1:]
    if not tail:
        # Nothing distinctive to match on; trust that the PID is alive.
        return bool(cmdline)
    return any(
        cmdline[i : i + len(tail)] == tail
        for i in range(len(cmdline) - len(tail) + 1)
    )


def get_dvc_lock_holder(wdir: str | None = None) -> dict | None:
    """Return the process holding DVC's repo-level lock, or ``None``.

    A long-running ``dvc pull``/``push`` (or another ``calkit run``) holds the
    repo-level lock (``.dvc/tmp/lock``), into which ``zc.lockfile`` writes the
    holder's PID. This lets callers report *what* is running---e.g. "a pull is
    in progress"---when a status check can't acquire the lock.

    Only meaningful right after a ``LockError``: the lock file persists with a
    stale PID after release, so the recorded PID is the genuine holder only when
    the lock is actually held. Even then the ``LockError`` may have come from a
    stage's own paths rather than the repo lock, since DVC releases the repo
    lock while a stage's command runs, leaving the caller's PID in the file, so
    that PID is never reported. Returns ``{"pid": int, "cmd": str}`` or
    ``None`` if it can't be determined (no lock file, an
    unparseable/hardlink-lock file, the caller's own PID, or the process is
    gone).
    """
    import psutil  # Always available as a DVC dependency

    lock_path = os.path.join(wdir or ".", ".dvc", "tmp", "lock")
    try:
        with open(lock_path) as f:
            content = f.read()
    except OSError:
        return None
    try:
        # zc.lockfile writes " <pid>\n"; hardlink locks use another format.
        pid = int(content.split()[0])
    except (ValueError, IndexError):
        return None
    # DVC releases the repo lock while a stage's command runs, so the caller
    # may have taken it and failed on the stage's rwlock instead
    if pid == os.getpid():
        return None
    try:
        proc = psutil.Process(pid)
        cmdline = proc.cmdline()
        # Drop the interpreter's full path so the command reads cleanly, e.g.
        # "calkit pull" rather than "/.../python /.../calkit pull".
        cmd = " ".join(
            ([os.path.basename(cmdline[0])] + cmdline[1:])
            if cmdline
            else [proc.name()]
        )
    except Exception:
        return None
    return {"pid": pid, "cmd": cmd}


def dvc_init_needs_subdir(wdir: str | None = None) -> bool:
    """Return whether ``dvc init`` here needs ``--subdir``.

    DVC refuses to initialize anywhere but the root of a Git repository
    unless told the project is a subdirectory of one. It doesn't assume
    so itself because a DVC repo in a subdirectory is its own project,
    with its own cache, remotes and pipeline, rather than part of the
    enclosing repo's; initializing one by accident in the wrong directory
    would be hard to notice, so DVC asks for the flag. A self-contained
    example living inside a larger repo is exactly that case.
    """
    import git
    from git import InvalidGitRepositoryError, NoSuchPathError

    base = os.path.abspath(wdir) if wdir else os.getcwd()
    try:
        repo = git.Repo(base, search_parent_directories=True)
    except (InvalidGitRepositoryError, NoSuchPathError):
        # No Git repo at all; the caller creates one here, so this becomes
        # the root and no --subdir is needed.
        return False
    root = repo.working_tree_dir
    if root is None:
        return False
    if os.path.realpath(root) == os.path.realpath(base):
        return False
    # A directory the enclosing repo ignores is not part of it, so it gets
    # its own repo and is therefore its own root. DVC refuses to
    # initialize into an ignored path anyway.
    return not enclosing_repo_ignores(base)


def find_project_needing_repo(wdir: str | None = None) -> str | None:
    """The folder of the project a folder is in if it has no DVC repo of its
    own and is in that of another project it isn't part of, with nothing
    tracked there yet, so its data would be stored as the other's.

    A subproject's is the top superproject in its neighbor. One with
    something tracked is left as it is, since its own repo couldn't get at
    that.
    """
    from dvc.exceptions import NotDvcRepoError

    import calkit.git

    project_dir = calkit.core.find_project_dir(wdir)
    try:
        root = os.path.realpath(dvc.repo.Repo.find_root(project_dir))
    except NotDvcRepoError:
        return None
    while project_dir != root:
        superproject_dir = calkit.core.get_superproject_dir(project_dir)
        if superproject_dir is None:
            break
        project_dir = superproject_dir
    if (
        root == project_dir
        or not os.path.isfile(os.path.join(project_dir, "calkit.yaml"))
        or not os.path.isfile(os.path.join(root, "calkit.yaml"))
        or os.path.isfile(os.path.join(project_dir, "dvc.lock"))
        # Its superproject's repo can be below it
        or os.path.relpath(project_dir, root).startswith("..")
    ):
        return None
    try:
        repo = calkit.git.get_repo(project_dir)
        same_repo = os.path.realpath(
            str(repo.working_tree_dir)
        ) == os.path.realpath(str(calkit.git.get_repo(root).working_tree_dir))
        pointers = repo.git.ls_files(
            "--cached", "--others", "--", os.path.join(project_dir, "*.dvc")
        )
    except Exception:
        return None
    return project_dir if same_repo and not pointers else None


def enclosing_repo_ignores(path: str | None = None) -> bool:
    """Return whether the Git repo above ``path`` ignores it.

    Scratch and test directories are routinely ignored by the repo that
    contains them, and such a directory is not part of that repo: it
    needs its own, rather than being treated as a subdirectory project.
    """
    import git
    from git import InvalidGitRepositoryError, NoSuchPathError

    base = os.path.abspath(path) if path else os.getcwd()
    try:
        repo = git.Repo(base, search_parent_directories=True)
    except (InvalidGitRepositoryError, NoSuchPathError):
        return False
    root = repo.working_tree_dir
    if root is None or os.path.realpath(root) == os.path.realpath(base):
        return False
    try:
        return bool(repo.ignored(base))
    except Exception:
        return False


def init(
    wdir: str | None = None, force: bool = False, quiet: bool = False
) -> int:
    """Initialize a DVC repo in ``wdir``, returning the exit code.

    Works out for itself whether DVC needs telling that the project is a
    subdirectory of a larger Git repo.
    """
    args = ["init"]
    if dvc_init_needs_subdir(wdir=wdir):
        args.append("--subdir")
    if force:
        args.append("--force")
    if quiet:
        args.append("--quiet")
    return run_dvc_command(args, cwd=wdir)


def read_lock_stages(wdir: str | None = None) -> dict:
    """The stages a ``dvc.lock`` records, or none if there isn't one."""
    fpath = os.path.join(wdir or ".", "dvc.lock")
    try:
        with open(fpath, encoding="utf-8") as f:
            data = calkit.core._load_yaml_readonly(f) or {}
    except OSError:
        return {}
    stages = data.get("stages") if isinstance(data, dict) else None
    return stages if isinstance(stages, dict) else {}


def read_lock_stages_at_ref(ref: str, wdir: str | None = None) -> dict:
    """The stages the ``dvc.lock`` committed at ``ref`` records.

    How a stage stood at an old commit can only be read from the record
    that commit carries, since there is nothing on disk there to hash.
    """
    import io

    import calkit.git

    repo = calkit.git.get_repo()
    rel = os.path.relpath(
        os.path.join(wdir or ".", "dvc.lock"), str(repo.working_dir)
    ).replace(os.sep, "/")
    blob = calkit.git.read_at_ref(repo, ref, rel)
    if blob is None:
        raise FileNotFoundError(f"No {rel} at {ref}")
    data = calkit.ryaml.load(io.StringIO(blob.decode())) or {}
    stages = data.get("stages") if isinstance(data, dict) else None
    return stages if isinstance(stages, dict) else {}


def matches_tracked_at_ref(
    repo: git.Repo, ref: str, path: str, content: bytes
) -> bool | None:
    """Whether a file has the content DVC tracked for it at a Git ref, by
    the hash in the ``.dvc`` file or ``dvc.lock`` committed there, with
    ``path`` from the top of the repo.

    None if that isn't known, e.g., it's in a folder whose list of files
    isn't in the cache, and False if DVC didn't track it.
    """
    import calkit.git

    def read_yaml(file_path: str) -> dict:
        blob = calkit.git.read_at_ref(repo, ref, file_path)
        if blob is None:
            return {}
        try:
            data = calkit.core._load_yaml_readonly(blob.decode())
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    root = str(repo.working_dir)
    # Older versions of DVC hashed text with LF line endings
    hashes = {
        hashlib.md5(c).hexdigest()
        for c in (content, content.replace(b"\r\n", b"\n"))
    }
    unknown = False
    # Tracked by itself or in a folder, by a file at any level above it
    folder = path
    while folder:
        tracked = folder
        folder = posixpath.dirname(folder)
        outs = [
            (posixpath.join(folder, str(out.get("path"))), out)
            for out in read_yaml(tracked + ".dvc").get("outs") or []
            if isinstance(out, dict)
        ]
        stages = read_yaml(posixpath.join(folder, "dvc.lock")).get("stages")
        if isinstance(stages, dict):
            # A lock's paths are from its stage's wdir, which only dvc.yaml
            # says
            defined = read_yaml(posixpath.join(folder, "dvc.yaml")).get(
                "stages"
            )
            for name, stage in stages.items():
                stage_def = (defined or {}).get(str(name).split("@")[0]) or {}
                wdir = str(stage_def.get("wdir") or "")
                outs += [
                    (posixpath.join(folder, wdir, str(out.get("path"))), out)
                    for out in (stage or {}).get("outs") or []
                    if isinstance(out, dict)
                ]
        for out_path, out in outs:
            out_path = posixpath.normpath(out_path)
            md5 = str(out.get("md5") or "")
            if out_path == path:
                return md5 in hashes
            if not path.startswith(out_path + "/"):
                continue
            manifest_path = next(
                (
                    p
                    for p in (
                        cache_path(md5, os.path.join(root, d))
                        for d in {folder, ""}
                    )
                    if p is not None
                ),
                None,
            )
            if manifest_path is None:
                unknown = True
                continue
            with open(manifest_path, encoding="utf-8") as f:
                entries = {e["relpath"]: e["md5"] for e in json.load(f)}
            return entries.get(path[len(out_path) + 1 :]) in hashes
    return None if unknown else False


def cache_path(md5: str, wdir: str | None = None) -> str | None:
    """Where a hash's contents sit in the local cache, if they're there."""
    root = wdir or "."
    for parts in (("files", "md5", md5[:2], md5[2:]), (md5[:2], md5[2:])):
        path = os.path.join(root, ".dvc", "cache", *parts)
        if os.path.isfile(path):
            return path
    return None


def split_lock_stage_name(stage_name: str) -> tuple[str | None, str]:
    """The directory of the ``dvc.lock`` recording a stage, and its name there.

    A subproject's stage run from its parent is named, e.g.,
    'sub/dvc.yaml:stage', with a backslash on Windows.
    """
    dvc_yaml, sep, name = stage_name.replace("\\", "/").rpartition(":")
    if sep and posixpath.basename(dvc_yaml) == "dvc.yaml":
        return posixpath.dirname(dvc_yaml) or None, name
    return None, stage_name


def stage_lock_hash(entry: dict) -> str:
    """A checksum of what a stage's ``dvc.lock`` entry says it ran and made.

    Built from its command, params, and each dep's and out's path and hash,
    rather than the entry as written, so a change in how DVC writes the
    file doesn't change it.
    """

    def files(key: str) -> list:
        return sorted(
            (
                {k: v for k, v in f.items() if k not in ("size", "nfiles")}
                for f in entry.get(key) or []
                if isinstance(f, dict)
            ),
            key=lambda f: str(f.get("path")),
        )

    data = {
        "cmd": entry.get("cmd"),
        "params": entry.get("params") or {},
        "deps": files("deps"),
        "outs": files("outs"),
    }
    content = json.dumps(data, sort_keys=True, default=str).encode()
    return "sha256:" + hashlib.sha256(content).hexdigest()


def configure_autostage(wdir: str | None = None) -> int:
    """Turn on DVC's autostage, if Calkit does, returning the exit code."""
    if not AUTOSTAGE:
        return 0
    return run_dvc_command(["config", "core.autostage", "true"], cwd=wdir)


def autostage_enabled(wdir: str | None = None) -> bool:
    """Whether what Calkit writes for the project is staged in Git.

    The same switch as DVC's own, so a commit gets ``dvc.lock`` and the
    files it records hashes of together, or neither.
    """
    from dvc.config import Config

    if not AUTOSTAGE:
        return False
    dvc_dir = os.path.join(wdir or "", ".dvc")
    if not os.path.isdir(dvc_dir):
        return False
    # Registered first, since DVC keeps the schema it builds for the first
    # config it reads, and every repo opened after would reject 'ck' remotes
    register_ck_scheme()
    value = Config(dvc_dir=dvc_dir, validate=False)["core"].get("autostage")
    return str(value).lower() in ("true", "yes", "1")


def run_dvc_command(
    argv: list[str],
    cwd: str | None = None,
    lock_timeout: float | None = None,
) -> int:
    """Run a DVC command, optionally in a specific working directory.

    Uses DVC's --cd flag to handle directory changes.

    If ``lock_timeout`` is given, DVC waits that many seconds for the repo lock
    instead of failing after its 3s default. ``pull``/``push`` use this because
    a background ``calkit status`` poller (e.g. the VS Code extension) or a
    concurrent run can briefly hold the lock---the original symptom in issue
    #942, where ``calkit pull`` failed and succeeded on a second try. See
    :func:`dvc_lock_timeout`.
    """
    # DVC would send the hub's token wherever the repo points a remote,
    # e.g., after a Git pull changed it, in the repo DVC's own --cd names,
    # if given, as with 'calkit dvc --cd path pull'
    wdir = cwd
    for i, arg in enumerate(argv):
        if arg == "--":
            break
        if arg == "--cd" and i + 1 < len(argv):
            wdir = os.path.join(cwd or "", argv[i + 1])
        elif arg.startswith("--cd="):
            wdir = os.path.join(cwd or "", arg.removeprefix("--cd="))
    clear_off_hub_auth(wdir=wdir)
    if cwd:
        argv = ["--cd", cwd] + argv
    # DVC changes this process's directory for --cd, and leaves it there
    prev_wdir = os.getcwd()
    try:
        if lock_timeout is not None:
            with dvc_lock_timeout(lock_timeout):
                return run_dvc_cli(argv)
        return run_dvc_cli(argv)
    finally:
        os.chdir(prev_wdir)


def make_remote_name(use_ck: bool = USE_CK_REMOTE_BY_DEFAULT) -> str:
    """Generate a DVC remote name based on the app name or a default."""
    return get_app_name() if not use_ck else "calkit"


def detect_calkit_remote_type(
    name: str, url: str
) -> Literal["ck", "http"] | None:
    """Detect whether a DVC remote is a Calkit remote, and its scheme.

    Returns ``"ck"`` or ``"http"`` for recognized Calkit remotes (including
    external project remotes named like ``"<base>:<owner>/<project>"``), or
    ``None`` if the remote isn't a Calkit remote we recognize.
    """
    candidates = {
        make_remote_name(use_ck=False),
        make_remote_name(use_ck=True),
    }
    name_matches = any(
        name == c or name.startswith(f"{c}:") for c in candidates
    )
    if not name_matches:
        return None
    # Schemes are case-insensitive, and DVC treats them so
    scheme = url.split("://", 1)[0].lower() if "://" in url else ""
    if scheme == "ck":
        return "ck"
    if scheme in ("http", "https"):
        return "http"
    return None


def is_on_hub(url: str, base_url: str) -> bool:
    """Whether a URL is on the hub's API, by its scheme, host, port, and
    path, so the hub's token is sent nowhere else.
    """
    from urllib.parse import urlsplit

    def port(parts: Any) -> int | None:
        return parts.port or {"http": 80, "https": 443}.get(parts.scheme)

    try:
        target, base = urlsplit(url.strip()), urlsplit(base_url)
        same_port = port(target) == port(base)
    except ValueError:
        return False
    base_path = base.path.rstrip("/")
    return (
        target.scheme.lower() in ("http", "https")
        and target.scheme.lower() == base.scheme.lower()
        and target.hostname is not None
        and target.hostname == base.hostname
        and same_port
        and target.username is None
        and target.password is None
        and (
            target.path == base_path or target.path.startswith(base_path + "/")
        )
    )


# What the hub's token is kept in for a remote, in its local config
REMOTE_AUTH_OPTIONS = (
    "custom_auth_header",
    "password",
    "auth",
    "token",
    "user",
)


def clear_off_hub_auth(wdir: str | None = None) -> list[str]:
    """Remove the hub's token from the local config of DVC remotes it wasn't
    stored for, returning their names.

    The repo says where its remotes are, so a pull can point one that has
    the token anywhere, which DVC would send it to. So the token is stored
    along with the remote's URL, in the local config, which a pull can't
    change, and it's removed if the repo's URL for that remote differs, or
    if it was stored without one for a URL off the hub. ``run_dvc_command``
    runs this first.
    """

    def is_hub_token(secret: object) -> bool:
        import jwt

        token = str(secret).removeprefix("Bearer ").strip()
        if token.startswith("ckp_"):
            return True
        # Older hub tokens are JWTs naming the token they are, and a hub
        # link's sessions' name their machine
        try:
            payload = jwt.decode(token, options={"verify_signature": False})
        except jwt.PyJWTError:
            return False
        return isinstance(payload, dict) and bool(
            {"token_id", "machine_id"} & payload.keys()
        )

    root = os.path.abspath(wdir or ".")
    while not os.path.isdir(os.path.join(root, ".dvc")):
        if os.path.dirname(root) == root:
            return []
        root = os.path.dirname(root)
    config_local = os.path.join(root, ".dvc", "config.local")
    if not os.path.isfile(config_local):
        return []
    try:
        local = ConfigObj(config_local, encoding="utf-8")
        shared_path = os.path.join(root, ".dvc", "config")
        shared = (
            ConfigObj(shared_path, encoding="utf-8")
            if os.path.isfile(shared_path)
            else {}
        )
    except Exception:
        return []
    cleared = []
    changed = False
    for section, options in list(local.items()):
        match = re.fullmatch(r'remote "(.+)"', section)
        if match is None or not isinstance(options, dict):
            continue
        # Only the hub's token, not credentials of the user's own for
        # remotes elsewhere, e.g., with a custom header of their own
        if not any(
            is_hub_token(options.get(k, "")) for k in ("password", "token")
        ):
            continue
        pinned = options.get("url")
        repo_url = (shared.get(section) or {}).get("url")
        if pinned and (repo_url is None or repo_url == pinned):
            continue
        # Stored before URLs were, for one still on the hub, so it's pinned
        # there rather than set up again
        if (
            not pinned
            and repo_url
            and is_on_hub(repo_url, calkit.hub.get_base_url())
        ):
            options["url"] = repo_url
            changed = True
            continue
        # The repo's URL wins again, without the token
        for option in (*REMOTE_AUTH_OPTIONS, "url"):
            options.pop(option, None)
        if not options:
            local.pop(section)
        cleared.append(match.group(1))
    if cleared or changed:
        local.write()
        for name in cleared:
            logger.warning(
                f"Removed the hub's token from DVC remote {name}, since its "
                "URL changed or wasn't stored with it; run 'calkit config "
                "remote-auth' to set it up again"
            )
    return cleared


def configure_remote(
    wdir: str | None = None, use_ck: bool = USE_CK_REMOTE_BY_DEFAULT
) -> str:
    """Configure a DVC remote for the current project."""
    try:
        project_name = calkit.detect_project_name(wdir=wdir)
    except ValueError as e:
        raise ValueError(f"Can't detect project name: {e}")
    # If Git origin is not set, set that
    repo = calkit.git.get_repo(wdir)
    try:
        repo.remote()
    except ValueError:
        warn("No Git remote defined; querying the hub")
        # Try to fetch Git repo URL from the hub
        try:
            project = calkit.hub.get(f"/projects/{project_name}")
            url = project["git_repo_url"]
        except Exception as e:
            raise ValueError(f"Could not fetch project info: {e}")
        if not url.endswith(".git"):
            url += ".git"
        repo.git.remote(["add", "origin", url])
    remote_name = make_remote_name(use_ck=use_ck)
    if use_ck:
        clear_remote_local_http_auth(remote_name=remote_name, wdir=wdir)
        remote_url = f"ck://{project_name}"
    else:
        base_url = calkit.hub.get_base_url()
        remote_url = f"{base_url}/projects/{project_name}/dvc"
    result = run_dvc_command(
        ["remote", "add", "-d", "-f", remote_name, remote_url],
        cwd=wdir,
    )
    if result != 0:
        raise RuntimeError(f"Failed to add DVC remote {remote_name}")
    if not use_ck:
        result = run_dvc_command(
            ["remote", "modify", remote_name, "auth", "custom"],
            cwd=wdir,
        )
        if result != 0:
            raise RuntimeError(
                f"Failed to configure auth for DVC remote {remote_name}"
            )
    return remote_name


def get_implied_remote_config(project_dir: str) -> dict[str, Any]:
    """DVC config for the remote of a project that doesn't configure one.

    A subproject with its own DVC repo shares its superproject's. Any other
    project that names a hub, e.g., one that shares a repo with others,
    stores its data there. Empty if neither applies, or if storing data on
    the hub was declined on this machine.
    """
    from copy import deepcopy

    from dvc.config import Config
    from dvc.exceptions import NotDvcRepoError

    import calkit.git

    if os.path.isfile(os.path.join(project_dir, DECLINED_STORAGE_PATH)):
        return {}
    superproject_dir = calkit.core.get_superproject_dir(project_dir)
    if superproject_dir is not None:
        try:
            root = dvc.repo.Repo.find_root(superproject_dir)
        except NotDvcRepoError:
            return get_implied_remote_config(superproject_dir)
        # The one found is another project's, which shares the repo
        if find_project_needing_repo(superproject_dir) is not None:
            return get_implied_remote_config(superproject_dir)
        # Its remotes' auth is used too, so it has to be safe to
        clear_off_hub_auth(wdir=root)
        config = Config(os.path.join(root, ".dvc"))
        if not config.get("remote"):
            return {}
        implied = {"remote": deepcopy(dict(config["remote"]))}
        default = config["core"].get("remote")
        if default:
            implied["core"] = {"remote": default}
        return implied
    info = calkit.load_calkit_info(wdir=project_dir, read_only=True)
    if not isinstance(info.get("hub"), str):
        return {}
    # The Git remote names the project at the top of the repo, not others
    if not info.get("name"):
        top_dir = calkit.git.get_repo(project_dir).working_tree_dir
        if os.path.realpath(str(top_dir)) != os.path.realpath(project_dir):
            return {}
    name = make_remote_name()
    url = f"ck://{calkit.detect_project_name(wdir=project_dir)}"
    return {"remote": {name: {"url": url}}, "core": {"remote": name}}


def _imply_remotes() -> None:
    """Make DVC use the remote a project implies when it configures none.

    Otherwise, a project in a folder of a repo, which a push of the repo
    adds to the hub without anyone connecting it, has nowhere for its data.
    It's worked out rather than written to ``.dvc/config``, so it can't
    disagree with ``calkit.yaml``.
    """
    from dvc.config import Config

    original_load = Config.load

    def load(self: Any, *args: Any, **kwargs: Any) -> None:
        original_load(self, *args, **kwargs)
        # The local one, since the other can be in a Git commit
        dvc_dir = self.local_dvc_dir
        if not dvc_dir or self["core"].get("remote"):
            return
        # Those added for imports, e.g., "calkit:owner/project", are only for
        # reading other projects' data
        remotes = self.get("remote") or {}
        if any(":" not in name for name in remotes):
            return
        project_dir = os.path.dirname(os.path.abspath(dvc_dir))
        if not os.path.isfile(os.path.join(project_dir, "calkit.yaml")):
            return
        try:
            implied = get_implied_remote_config(project_dir)
        except Exception as e:
            logger.debug(f"Can't tell DVC remote for {project_dir}: {e}")
            return
        if not implied:
            return
        register_ck_scheme()
        self["remote"] = {**implied["remote"], **remotes}
        if "core" in implied:
            self["core"]["remote"] = implied["core"]["remote"]

    Config.load = load


_imply_remotes()


def clear_remote_local_http_auth(
    remote_name: str | None = None, wdir: str | None = None
) -> None:
    """Remove HTTP-specific local auth settings for a DVC remote.

    This clears values written to ``.dvc/config.local`` by HTTP auth setup.
    """
    if remote_name is None:
        remote_name = make_remote_name()
    config_local = Path(wdir or ".") / ".dvc" / "config.local"
    if not config_local.is_file():
        return
    cfg = ConfigObj(str(config_local), encoding="utf-8")
    section_name = f'remote "{remote_name}"'
    remote = cfg.get(section_name)
    if not isinstance(remote, dict):
        return
    changed = False
    for option in REMOTE_AUTH_OPTIONS:
        if option in remote:
            remote.pop(option)
            changed = True
    if not changed:
        return
    # Along with the URL it was stored for, so the repo's is used again
    remote.pop("url", None)
    if not remote:
        cfg.pop(section_name, None)
    cfg.write()


def set_remote_auth(
    remote_name: str | None = None,
    always_auth: bool = False,
    wdir: str | None = None,
):
    """Get a token and set it in the local DVC config so we can interact with
    the hub as an HTTP remote.

    Note: This only applies to HTTP remotes. The ck:// scheme doesn't need
    HTTP auth configuration.
    """
    if remote_name is None:
        remote_name = make_remote_name()
    # So a token stored for a URL the repo has since changed isn't kept
    # with it
    clear_off_hub_auth(wdir=wdir)
    # Check if this is a ck:// remote (doesn't need HTTP auth)
    remotes = get_remotes(wdir=wdir)
    remote_url = remotes.get(remote_name, "")
    if remote_url.lower().startswith("ck://"):
        clear_remote_local_http_auth(remote_name=remote_name, wdir=wdir)
        logger.info(
            f"Remote {remote_name} uses ck:// scheme; skipping HTTP auth setup"
        )
        return
    # The token is the user's own, and a repo can point a remote named like
    # the hub's anywhere, so it only goes to the hub it came from
    base_url = calkit.hub.get_base_url().rstrip("/")
    if not is_on_hub(remote_url, base_url):
        # Including any set while it pointed at the hub
        clear_remote_local_http_auth(remote_name=remote_name, wdir=wdir)
        logger.warning(
            f"Not setting up authentication for DVC remote {remote_name}, "
            f"since its URL ({remote_url}) isn't on the hub ({base_url})"
        )
        return
    # A hub link's session can't make a lasting token, and its own are
    # short-lived, so neither goes in the config; a remote set up before
    # keeps working, and 'ck://' ones get the session's token as they go
    if calkit.hub.uses_link(base_url):
        config_local = os.path.join(wdir or ".", ".dvc", "config.local")
        local = (
            ConfigObj(config_local, encoding="utf-8")
            if os.path.isfile(config_local)
            else {}
        )
        section = local.get(f'remote "{remote_name}"')
        if not isinstance(section, dict) or not section.get("password"):
            logger.warning(
                f"DVC remote {remote_name} can't be authenticated in a hub "
                "session; 'calkit update hub' switches it to Calkit's ck:// "
                "scheme, which can"
            )
        return
    settings = calkit.config.read()
    if settings.dvc_token is None or always_auth:
        logger.info("Creating token for DVC scope")
        token = calkit.hub.post(
            "/user/tokens", json=dict(expires_days=365, scope="dvc")
        )["access_token"]
        settings.dvc_token = token
        settings.write()
    # The URL it's for goes first, in the local config, which the repo can't
    # change, so the token only goes where it was meant to, and isn't
    # cleared by the next command as a token without one
    r3 = run_dvc_command(
        ["remote", "modify", "--local", remote_name, "url", remote_url],
        cwd=wdir,
    )
    r1 = run_dvc_command(
        [
            "remote",
            "modify",
            "--local",
            remote_name,
            "custom_auth_header",
            "Authorization",
        ],
        cwd=wdir,
    )
    r2 = run_dvc_command(
        [
            "remote",
            "modify",
            "--local",
            remote_name,
            "password",
            f"Bearer {settings.dvc_token}",
        ],
        cwd=wdir,
    )
    if r1 != 0 or r2 != 0 or r3 != 0:
        raise RuntimeError(
            f"Failed to set DVC remote authentication for {remote_name}"
        )


def add_external_remote(
    owner_name: str,
    project_name: str,
    use_ck: bool = USE_CK_REMOTE_BY_DEFAULT,
) -> dict:
    if use_ck:
        remote_url = f"ck://{owner_name}/{project_name}"
    else:
        base_url = calkit.hub.get_base_url()
        remote_url = f"{base_url}/projects/{owner_name}/{project_name}/dvc"
    remote_name = (
        f"{make_remote_name(use_ck=use_ck)}:{owner_name}/{project_name}"
    )
    run_dvc_command(["remote", "add", "-f", remote_name, remote_url])
    if not use_ck:
        run_dvc_command(["remote", "modify", remote_name, "auth", "custom"])
        set_remote_auth(remote_name)
    return {"name": remote_name, "url": remote_url}


def read_pipeline(wdir: str = ".") -> dict:
    fpath = os.path.join(wdir, "dvc.yaml")
    if not os.path.isfile(fpath):
        return {}
    with open(fpath) as f:
        return calkit.ryaml.load(f)


def get_remotes(
    wdir: str | None = None, include_implied: bool = True
) -> dict[str, str]:
    """Get a dictionary of DVC remotes, keyed by name, with URL as the
    value.

    Implied remotes are those a project uses when it configures none; see
    ``get_implied_remote_config``.
    """
    from dvc.exceptions import NotDvcRepoError

    try:
        repo = get_dvc_repo(wdir)
    except NotDvcRepoError:
        return {}
    try:
        config = repo.config if include_implied else repo.config.read()
        remote_cfg = config.get("remote", {})
        if not isinstance(remote_cfg, dict):
            return {}
        remotes: dict[str, str] = {}
        for name, cfg in remote_cfg.items():
            if isinstance(name, str) and isinstance(cfg, dict):
                url = cfg.get("url")
                if isinstance(url, str):
                    remotes[name] = url
        return remotes
    finally:
        repo.close()


def get_isolated_subproject_paths() -> list[str]:
    """Paths of subprojects with their own DVC repos, i.e., isolated ones,
    including nested ones.
    """

    def visit(wdir: str) -> None:
        try:
            info = calkit.load_calkit_info(wdir=wdir, read_only=True)
            entries = info.get("subprojects") or []
        except Exception as e:
            # One that can't be read shouldn't hold up the others
            logger.warning(f"Can't read subprojects of {wdir}: {e}")
            return
        for entry in entries:
            path = entry.get("path") if isinstance(entry, dict) else None
            if not isinstance(path, str):
                continue
            path = Path(os.path.normpath(os.path.join(wdir, path))).as_posix()
            real = os.path.realpath(path)
            if real in seen:
                continue
            seen.add(real)
            if os.path.isdir(os.path.join(path, ".dvc")):
                paths.append(path)
            if os.path.isfile(os.path.join(path, "calkit.yaml")):
                visit(path)

    paths: list[str] = []
    seen = {os.path.realpath(".")}
    visit(".")
    return paths


def get_missing_outs(wdir: str | None = None) -> list[str]:
    """Get the paths of DVC outputs whose recorded data isn't in the
    workspace.

    An output of a stage that has never run has no recorded data, so it
    isn't missing.
    """
    repo = get_dvc_repo(wdir)
    try:
        return sorted(
            str(out).replace(os.sep, "/")
            for out in repo.index.outs
            if out.use_cache and out.hash_info and out.workspace_status()
        )
    finally:
        repo.close()


def list_paths(wdir: str | None = None, recursive=False) -> list[str]:
    """List paths tracked with DVC."""
    return [
        p.get("path", "") for p in list_files(wdir=wdir, recursive=recursive)
    ]


def list_files(wdir: str | None = None, recursive=True) -> list[dict]:
    """Return a list with all files in DVC, including their path and md5
    checksum.
    """
    dvc_repo = get_dvc_repo(wdir)
    return dvc_repo.ls(".", dvc_only=True, recursive=recursive)


def get_output_revisions(path: str):
    """Get all revisions of a pipeline output."""
    pass


def out_paths_from_stage(dvc_stage: dict) -> list[str]:
    """Get output paths from a DVC stage dictionary taking into account that
    some might be single key dictionaries.
    """
    outs = dvc_stage.get("outs", [])
    out_paths = []
    for out in outs:
        if isinstance(out, str):
            out_paths.append(out)
        elif isinstance(out, dict):
            out_path = list(out.keys())[0]
            out_paths.append(out_path)
    return out_paths


def get_lock_out_paths(wdir: str | None = None) -> list[str]:
    """Paths of the outputs recorded in ``dvc.lock``, as POSIX paths.

    A stage iterated over values is written there once per item, so this
    is the one place its outputs' concrete paths appear.
    """
    lock_path = os.path.join(wdir or ".", "dvc.lock")
    if not os.path.isfile(lock_path):
        return []
    with open(lock_path) as f:
        lock = calkit.ryaml.load(f) or {}
    paths = []
    for stage in (lock.get("stages") or {}).values():
        for out in stage.get("outs") or []:
            if isinstance(out, dict) and "path" in out:
                paths.append(Path(out["path"]).as_posix())
    return paths


def get_cached_out_paths(wdir: str | None = None) -> set[str]:
    """Paths of the pipeline outputs DVC caches, and so ignores, as POSIX
    paths relative to the project root.
    """
    repo = get_dvc_repo(wdir)
    try:
        return {
            Path(os.path.relpath(out.fs_path, repo.root_dir)).as_posix()
            for out in repo.index.outs
            if out.use_scm_ignore
        }
    finally:
        repo.close()


def restore_output_ignores(wdir: str | None = None) -> list[str]:
    """Re-ignore the pipeline's cached outputs that exist but aren't ignored.

    When a command fails, DVC removes every ignore entry it added during
    it, including those for stages that ran successfully and are recorded
    in ``dvc.lock`` -- so after a failed repro their outputs show up as
    untracked files, ready to be committed to Git alongside DVC's copy.
    Returns the ``.gitignore`` files written.
    """
    repo = get_dvc_repo(wdir)
    written = []
    for out in repo.index.outs:
        if not out.use_scm_ignore or not out.exists:
            continue
        gitignore = repo.scm.ignore(out.fs_path)
        if gitignore:
            written.append(gitignore)
    return written


def get_git_output_paths(  # type: ignore[no-any-unimported]
    dvc_repo: dvc.repo.Repo | None = None,
    ck_info: dict | None = None,
    wdir: str | None = None,
) -> dict[str, str]:
    """Get the pipeline outputs declared to be stored in Git, each mapped to
    the name of the stage that makes it, as DVC names it from ``wdir``,
    e.g., ``name@item`` for an iterated stage, or ``sub/dvc.yaml:name`` for
    an inline subproject's.

    Paths are absolute and posix.
    An iterated stage's paths are templates, so its outputs are found in
    DVC's index, which ``dvc_repo`` can have built; without a ``dvc_repo``,
    they're left out.
    """
    import calkit.latex
    import calkit.markdown
    import calkit.pipeline
    from calkit.models.pipeline import (
        JsonToLatexStage,
        JupyterNotebookStage,
        LatexStage,
        MarimoHtmlWasmStage,
        PathOutput,
        Pipeline,
        QuestionsToLatexStage,
        ReferencesCheckStage,
    )

    base = Path(wdir or ".").resolve()
    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir)
    # Markdown stages stand for the stages their blocks declare, and an
    # iterated one finding paths for a stage per item
    try:
        expanded = calkit.pipeline.expand_found_paths(
            calkit.markdown.expand_ck_info(ck_info, wdir=wdir).ck_info,
            wdir=wdir,
        )
        stages = Pipeline.model_validate(expanded["pipeline"]).stages
    except Exception:
        stages = {}
    git_out_paths: dict[str, str] = {}
    # Iterated stages' outputs stored in Git, by their positions among its
    # DVC outs, by stage name, since their paths are templates
    iterated: dict[str, list[int]] = {}
    for name, stage in stages.items():
        outs = [o for o in stage.outputs or [] if isinstance(o, PathOutput)]
        if isinstance(stage, JupyterNotebookStage):
            outs += stage.notebook_outputs
        elif isinstance(stage, MarimoHtmlWasmStage):
            outs += stage.app_outputs
        elif isinstance(stage, ReferencesCheckStage):
            outs += stage.check_outputs
        if stage.scheduler_log_output is not None:
            outs.append(stage.scheduler_log_output)
        # By the name of the stage that makes each
        paths = [(out.path, name) for out in outs if out.storage == "git"]
        # Generated LaTeX and reference reports are stored in Git unless
        # they say otherwise
        if isinstance(
            stage,
            (JsonToLatexStage, QuestionsToLatexStage, ReferencesCheckStage),
        ):
            paths += [
                (out, name)
                for out in stage.outputs or []
                if isinstance(out, str)
            ]
        if isinstance(stage, LatexStage):
            if stage.pdf_storage == "git":
                paths.append((stage.pdf_path, name))
            # Each diff is a stage of its own
            if stage.diff_pdf_storage == "git":
                paths += [
                    (path, calkit.latex.get_diff_stage_name(name, *pair))
                    for pair, path in zip(stage.diff_pairs, stage.diff_paths)
                ]
        if stage.iterate_over:
            # Matching paths to templates could match another output's
            try:
                dvc_out_paths = [
                    out if isinstance(out, str) else next(iter(out))
                    for out in stage.to_dvc().get("outs", [])
                ]
            except Exception:
                dvc_out_paths = []
            template_paths = {posixpath.normpath(p) for p, _ in paths}
            iterated[name] = [
                i
                for i, out_path in enumerate(dvc_out_paths)
                if posixpath.normpath(out_path) in template_paths
            ]
            continue
        for p, stage_name in paths:
            path = Path(os.path.normpath(base / (stage.wdir or "") / p))
            git_out_paths[path.as_posix()] = stage_name
    if any(iterated.values()) and dvc_repo is not None:
        dvc_yaml_path = base / "dvc.yaml"
        for dvc_stage in dvc_repo.index.stages:
            # A .dvc file's stage, e.g., that of a file added to or imported
            # with DVC, has no name
            dvc_name = getattr(dvc_stage, "name", None)
            if not dvc_name:
                continue
            positions = iterated.get(dvc_name.split("@")[0])
            if not positions:
                continue
            if Path(dvc_stage.path).resolve() != dvc_yaml_path:
                continue
            for i in positions:
                if i < len(dvc_stage.outs):
                    out_path = Path(dvc_stage.outs[i].fs_path).resolve()
                    git_out_paths[out_path.as_posix()] = dvc_name
    # An inline subproject's stages are run from here, but an isolated one,
    # with its own DVC repo, runs on its own
    for subproject in ck_info.get("subprojects") or []:
        if not isinstance(subproject, dict) or not subproject.get("path"):
            continue
        sp = Path(subproject["path"]).as_posix().strip("/")
        sp_dir = base / sp
        if not sp_dir.is_dir() or (sp_dir / ".dvc").is_dir():
            continue
        for sp_out_path, name in get_git_output_paths(
            dvc_repo=dvc_repo, wdir=str(sp_dir)
        ).items():
            lock_dir, lock_name = split_lock_stage_name(name)
            sp_lock_dir = posixpath.join(sp, lock_dir) if lock_dir else sp
            git_out_paths[sp_out_path] = f"{sp_lock_dir}/dvc.yaml:{lock_name}"
    return git_out_paths


def get_unstored_output_files(  # type: ignore[no-any-unimported]
    dvc_repo: dvc.repo.Repo | None = None,
    ck_info: dict | None = None,
    wdir: str | None = None,
    stages: Container[str] | None = None,
    tracked: bool = False,
) -> list[dict]:
    """Find files in pipeline outputs stored in Git that neither Git nor DVC
    stores.

    These are files Git ignores, unless .dvcignore excludes them too, e.g.,
    by the output's ``ignore``, so DVC doesn't hash them either.
    The output is then complete here but not in a clone, where it doesn't
    match dvc.lock, so its stage looks stale.
    With ``tracked``, they're instead files Git tracks that both ignore, so
    DVC doesn't hash them, but Git stores them anyway.

    Each has the output's ``path``, the ``stage`` that makes it, as DVC
    names it, the ``files``, and the ``rules`` that ignore them, e.g.,
    ``'*.log' in .gitignore``.
    Paths are relative to ``wdir``.
    ``stages`` limits it to the outputs of those.
    Without a ``dvc_repo``, iterated stages' outputs and what DVC tracks or
    ignores can't be told, so they're left out.
    """
    import subprocess

    import calkit.git

    base = Path(wdir or ".").resolve()
    repo = calkit.git.get_repo(wdir)
    root = Path(repo.working_dir).resolve()

    def rel(path: str | Path) -> str:
        return Path(os.path.relpath(path, base)).as_posix()

    unstored: list[dict] = []
    if tracked and dvc_repo is None:
        return unstored
    git_out_paths = {
        path: stage
        for path, stage in get_git_output_paths(
            dvc_repo=dvc_repo, ck_info=ck_info, wdir=wdir
        ).items()
        if (stages is None or stage in stages) and os.path.exists(path)
    }
    # What DVC caches is ignored by Git on purpose
    cached_out_paths = (
        set()
        if dvc_repo is None or not git_out_paths
        else {
            Path(out.fs_path).resolve().as_posix()
            for out in dvc_repo.index.outs
            if out.use_cache
        }
    )
    # Whether each path is in an output DVC caches, and the output stored in
    # Git it's in, if any, worked out with strings and saved per directory,
    # since an output can have many files
    containing: dict[str, tuple[bool, str | None]] = {}

    def get_containing(path: str) -> tuple[bool, str | None]:
        if path not in containing:
            parent = posixpath.dirname(path)
            in_cached, out_path = (
                (False, None) if parent == path else get_containing(parent)
            )
            if path in cached_out_paths:
                in_cached = True
            if path in git_out_paths:
                out_path = path
            containing[path] = (in_cached, out_path)
        return containing[path]

    # Files Git ignores in outputs stored in Git, with the output of each
    out_path_by_file: dict[str, str] = {}
    root_posix = root.as_posix()
    out_paths = list(git_out_paths)
    # Chunked to stay under command line length limits
    for i in range(0, len(out_paths), 100):
        listing = repo.git.ls_files(
            "-z",
            "--cached" if tracked else "--others",
            "--ignored",
            "--exclude-standard",
            "--",
            *[f":(literal){p}" for p in out_paths[i : i + 100]],
        )
        for git_path in listing.split("\0"):
            if not git_path:
                continue
            path = posixpath.join(root_posix, git_path)
            # Within its output, or the output itself, if it's a file
            in_cached, out_path = get_containing(path)
            if out_path is not None and not in_cached:
                out_path_by_file[path] = out_path
    dvcignored = _get_dvcignored_paths(dvc_repo, list(out_path_by_file))
    files_by_out: dict[str, list[str]] = {}
    for path, out_path in out_path_by_file.items():
        if (path in dvcignored) == tracked:
            files_by_out.setdefault(out_path, []).append(path)
    if files_by_out:
        # What ignores each, in one call
        all_files = [
            Path(p).relative_to(root).as_posix()
            for files in files_by_out.values()
            for p in files
        ]
        result = subprocess.run(
            ["git", "check-ignore", "-v", "-z", "--stdin"],
            input="\0".join(all_files) + "\0",
            capture_output=True,
            text=True,
            cwd=root,
        )
        fields = result.stdout.split("\0")
        rule_by_path = {}
        for n in range(0, len(fields) - 3, 4):
            source, _, pattern, git_path = fields[n : n + 4]
            if not os.path.isabs(source):
                source = rel(root / source)
            rule_by_path[(root / git_path).as_posix()] = (
                f"'{pattern}' in {source}"
            )
        for out_path, files in files_by_out.items():
            unstored.append(
                dict(
                    path=rel(out_path),
                    stage=git_out_paths[out_path],
                    files=[rel(p) for p in files],
                    rules=list(
                        dict.fromkeys(
                            rule_by_path[p] for p in files if p in rule_by_path
                        )
                    ),
                )
            )
    return unstored


def _get_dvcignored_paths(  # type: ignore[no-any-unimported]
    dvc_repo: dvc.repo.Repo | None, paths: list[str]
) -> set[str]:
    """Get which of ``paths``, absolute and posix, .dvcignore excludes.

    Checked a directory at a time, since an output can have many.
    """
    if dvc_repo is None or not paths:
        return set()
    dvcignore = dvc_repo.dvcignore
    # DVC's root may not be resolved, e.g., a temporary directory on macOS,
    # and it only knows paths under it as it is
    dvc_root = Path(dvc_repo.root_dir)
    dvc_root_resolved = dvc_root.resolve()

    def to_dvc_path(path: str) -> str:
        return str(dvc_root / os.path.relpath(path, dvc_root_resolved))

    dir_is_ignored: dict[str, bool] = {}

    def is_dir_ignored(dir_path: str) -> bool:
        # DVC doesn't look inside an excluded directory
        if dir_path not in dir_is_ignored:
            path = Path(dir_path)
            if path == dvc_root_resolved or not path.is_relative_to(
                dvc_root_resolved
            ):
                dir_is_ignored[dir_path] = False
            else:
                dir_is_ignored[dir_path] = is_dir_ignored(
                    path.parent.as_posix()
                ) or dvcignore.is_ignored_dir(to_dvc_path(dir_path))
        return dir_is_ignored[dir_path]

    names_by_dir: dict[str, list[str]] = {}
    for path in paths:
        names_by_dir.setdefault(posixpath.dirname(path), []).append(
            posixpath.basename(path)
        )
    ignored: set[str] = set()
    for dir_path, names in names_by_dir.items():
        if is_dir_ignored(dir_path):
            excluded = set(names)
        else:
            _, kept = dvcignore(to_dvc_path(dir_path), [], list(names))
            excluded = set(names) - set(kept)
        ignored.update(posixpath.join(dir_path, name) for name in excluded)
    return ignored


def get_unstored_files_text(files: list[str], rules: list[str]) -> str:
    """Get a short description of files stored nowhere, naming the first few
    and what excludes them.
    """
    n_shown = 3
    text = ", ".join(files[:n_shown])
    if len(files) > n_shown:
        text += f", and {len(files) - n_shown} more"
    if rules:
        text += f" ({', '.join(rules)})"
    return text


def force_add_ignored_files(
    repo: git.Repo, paths: list[str], dry_run: bool = False
) -> list[str]:
    """Add files to Git in spite of the rules that ignore them, unless
    they're larger than ``LARGE_MB``, since Git history keeps them for good.

    Returns those too large, which aren't added.
    """
    too_large = [
        p
        for p in paths
        if os.path.isfile(p) and os.path.getsize(p) > LARGE_MB * 1024**2
    ]
    if dry_run:
        return too_large
    to_add = [os.path.abspath(p) for p in paths if p not in too_large]
    root = os.path.realpath(repo.working_dir)
    _ensure_notebooks_are_not_filtered(
        repo,
        [
            Path(os.path.relpath(os.path.realpath(p), root)).as_posix()
            for p in to_add
        ],
    )
    # Chunked to stay under command line length limits
    for i in range(0, len(to_add), 100):
        repo.git.add(
            "-f", "--", *[f":(literal){p}" for p in to_add[i : i + 100]]
        )
    return too_large


def stage_git_outputs(
    repo: git.Repo, paths: list[str], dry_run: bool = False
) -> list[str]:
    """Stage pipeline outputs stored in Git, deletions included, except files
    Git doesn't track yet that are larger than ``LARGE_MB``, since Git
    history keeps them for good.

    Returns those too large, relative to the repo's root, which aren't
    staged.
    """
    root = Path(repo.working_dir)
    literal_paths = [f":(literal){p}" for p in paths]

    def list_files(*args: str) -> list[str]:
        # Chunked to stay under command line length limits
        return [
            p
            for i in range(0, len(paths), 100)
            for p in repo.git.ls_files(
                "-z", *args, "--", *literal_paths[i : i + 100]
            ).split("\0")
            if p
        ]

    new_paths = list_files("--others", "--exclude-standard")
    too_large = [
        p
        for p in new_paths
        if os.path.isfile(root / p)
        and os.path.getsize(root / p) > LARGE_MB * 1024**2
    ]
    if dry_run:
        return too_large
    _ensure_notebooks_are_not_filtered(
        repo, new_paths + list_files("--modified")
    )
    excludes = [f":(top,literal,exclude){p}" for p in too_large]
    for i in range(0, len(paths), 100):
        repo.git.add("-A", "--", *literal_paths[i : i + 100], *excludes)
    return too_large


def _ensure_notebooks_are_not_filtered(
    repo: git.Repo, paths: list[str]
) -> None:
    """Exempt notebooks among ``paths``, relative to the repo's root, from a
    clean filter like nbstripout, which would store different bytes in Git
    than DVC hashes.
    """
    import calkit.git

    for path in paths:
        if path.endswith(".ipynb"):
            calkit.git.ensure_path_is_not_filtered(repo, path)


def untrack_files(repo: git.Repo, paths: list[str]) -> None:
    """Remove files from Git, keeping them in the working tree."""
    abs_paths = [os.path.abspath(p) for p in paths]
    # Chunked to stay under command line length limits
    for i in range(0, len(abs_paths), 100):
        repo.git.rm(
            "-q",
            "--cached",
            "--",
            *[f":(literal){p}" for p in abs_paths[i : i + 100]],
        )


def get_too_large_text(paths: list[str]) -> str:
    """Get what to say about files in outputs stored in Git that are too
    large to add to it.
    """
    n_files_txt = f"{len(paths)} file{'s' if len(paths) > 1 else ''}"
    return (
        f"Not adding {n_files_txt} in outputs stored in Git to it, since "
        f"they're larger than {LARGE_MB} MB: "
        f"{get_unstored_files_text(paths, [])}; add them to the output's "
        "'ignore' list, or store it with DVC"
    )


def get_stage_output_dvc_files(
    dvc_stages: dict, wdir: str | None = None
) -> list[dict]:
    """The .dvc files, e.g., from adding a figure with DVC by hand, for paths
    a pipeline stage makes now, each with the output's ``path``, its
    ``dvc_file``, both relative to ``wdir``, and the ``stage``.

    DVC refuses a pipeline with both, as overlapping outputs, and the stage
    is what says how the path is made, so the .dvc file is the one to go.
    Only checks whether files exist, so it's fast enough to run whenever the
    pipeline is compiled.
    """
    base = wdir or "."
    found = []
    for name, stage in dvc_stages.items():
        stage_wdir = stage.get("wdir") or ""
        for out in stage.get("outs") or []:
            path = next(iter(out)) if isinstance(out, dict) else out
            if not isinstance(path, str) or "${" in path:
                continue
            path = posixpath.normpath(posixpath.join(stage_wdir, path))
            dvc_file = path.rstrip("/") + ".dvc"
            if os.path.isfile(os.path.join(base, dvc_file)):
                found.append(
                    {"path": path, "dvc_file": dvc_file, "stage": name}
                )
    return found


def record_stage_output_dvc_file(
    overlap: dict, dvc_stage: dict, wdir: str | None = None
) -> bool:
    """Copy the hash from a stage output's own .dvc file to ``dvc.lock``, so
    the data can still be pulled once that file is removed.

    ``overlap`` is an item from ``get_stage_output_dvc_files``. Only the
    output is recorded, so a stage that hasn't run stays stale, and an
    output ``dvc.lock`` already records is left as is.

    Returns whether the .dvc file can be removed, which it can't if it
    doesn't list the output, since its hash wasn't found to keep.
    """
    import calkit.git

    base = wdir or "."
    with open(os.path.join(base, overlap["dvc_file"])) as f:
        dvc_file = calkit.ryaml.load(f) or {}
    dvc_file_wdir = posixpath.join(
        posixpath.dirname(overlap["dvc_file"]), dvc_file.get("wdir") or ""
    )
    dvc_out = next(
        (
            out
            for out in dvc_file.get("outs") or []
            if posixpath.normpath(
                posixpath.join(dvc_file_wdir, out.get("path", ""))
            )
            == overlap["path"]
        ),
        None,
    )
    if dvc_out is None:
        return False
    hash_keys = ("md5", "etag", "checksum", "files")
    if not any(k in dvc_out for k in hash_keys):
        return True
    hashes = {
        k: dvc_out[k]
        for k in (*hash_keys, "size", "nfiles", "hash")
        if k in dvc_out
    }
    lock_path = os.path.join(base, "dvc.lock")
    lock: dict = {}
    if os.path.isfile(lock_path):
        with open(lock_path) as f:
            lock = calkit.ryaml.load(f) or {}
    lock.setdefault("schema", "2.0")
    stages = lock.setdefault("stages", {})
    entry = stages.setdefault(overlap["stage"], {"cmd": dvc_stage.get("cmd")})
    outs = entry.setdefault("outs", [])
    # As the stage declares it, e.g., with a trailing slash, for DVC to match
    stage_wdir = dvc_stage.get("wdir") or ""
    declared = [
        next(iter(out)) if isinstance(out, dict) else out
        for out in dvc_stage.get("outs") or []
    ]
    out_path = next(
        (
            p
            for p in declared
            if posixpath.normpath(posixpath.join(stage_wdir, p))
            == overlap["path"]
        ),
        posixpath.relpath(overlap["path"], stage_wdir or "."),
    )
    if any(out.get("path") == out_path for out in outs):
        return True
    outs.append({"path": out_path, **hashes})
    newline = calkit.git.get_checkout_newline(lock_path)
    with open(lock_path, "w", newline=newline) as f:
        calkit.ryaml.dump(lock, f)
    return True


def untrack_cached_stage_outputs(
    dvc_stages: dict, wdir: str | None = None
) -> list[dict]:
    """Stop Git tracking what a stage stores with DVC, e.g., a figure
    imported from Overleaf before its stage was, which DVC refuses to save
    as an output, returning each one's ``path`` and ``stage``.

    The stage says where it's stored, as ``calkit check storage --fix``
    takes it to. The files stay as they are, and DVC ignores them in Git
    when it saves them. One ``git ls-files``, so fast enough to run before
    every run.
    """
    import calkit.git

    outs: dict[str, str] = {}
    for name, stage in dvc_stages.items():
        stage_wdir = stage.get("wdir") or ""
        for out in stage.get("outs") or []:
            if isinstance(out, dict):
                path, opts = next(iter(out.items()))
                if (opts or {}).get("cache") is False:
                    continue
            else:
                path = out
            if not isinstance(path, str) or "${" in path:
                continue
            path = posixpath.normpath(posixpath.join(stage_wdir, path))
            outs[path.rstrip("/")] = name
    if not outs:
        return []
    repo = calkit.git.get_repo(wdir)
    root = Path(repo.working_dir).resolve()
    base = Path(wdir or ".").resolve()
    tracked = set()
    paths = list(outs)
    for i in range(0, len(paths), 100):
        listed = repo.git.ls_files(
            "-z", "--", *[str(base / p) for p in paths[i : i + 100]]
        )
        tracked |= {
            Path(os.path.relpath(root / p, base)).as_posix()
            for p in listed.split("\0")
            if p
        }
    untracked = [
        {"path": path, "stage": name}
        for path, name in outs.items()
        if path in tracked or any(t.startswith(path + "/") for t in tracked)
    ]
    for found in untracked:
        repo.git.rm("-r", "-q", "--cached", "--", str(base / found["path"]))
    return untracked


def get_storage_problems(  # type: ignore[no-any-unimported]
    wdir: str | None = None,
    large_mb: float | None = LARGE_MB,
    dvc_repo: dvc.repo.Repo | None = None,
    ck_info: dict | None = None,
) -> list[dict]:
    """Find paths whose tracking disagrees with where they're declared to be
    stored.

    Each has the ``path``, relative to ``wdir``, its ``kind``, the pipeline
    ``stage`` or ``dvc_file`` that declares it, if any, ``store_in``, the
    system it belongs in, or None if that can't be told, and a ``message``.
    The kinds are:

    - ``both``: tracked by Git and cached by DVC, so it belongs in DVC,
      unless it was added on its own and differs from its ``.dvc`` file,
      with the ``files`` in both if a directory has others only in Git.
    - ``ignored``: a pipeline output stored in Git that Git ignores, with
      the ``files`` in it Git ignores.
    - ``ignored-files``: a pipeline output stored in Git with ``files`` in
      it that Git ignores, from ``get_unstored_output_files``, so leaving out
      those .dvcignore excludes too.
    - ``excluded-tracked``: a pipeline output stored in Git with ``files``
      in it Git still tracks that both it and .dvcignore leave out, e.g., by
      the output's ``ignore``, so DVC doesn't hash them.
    - ``zipped``: stored zipped with DVC, but tracked by Git too.
    - ``large``: tracked by Git, and larger than ``large_mb``, which is only
      advice; None skips this check.
    - ``stage-output-dvc-file``: made by a pipeline ``stage`` and tracked by
      its own ``dvc_file`` too, e.g., added with DVC by hand before the
      stage was, which belongs to the stage. DVC can't index a project like
      that, so if there are any, they're all that's reported.
    - ``stage-output-in-dvc-dir``: made by a pipeline ``stage``, and inside
      a directory ``dvc_file`` tracks, which DVC refuses to run. Left to the
      user, since the .dvc file can cover data the stage doesn't make.

    Building DVC's index is most of the cost, and loading calkit.yaml much
    of the rest, so a ``dvc_repo`` that has built it, and ``ck_info``, can
    be passed in.
    """
    import bisect
    import itertools

    import calkit.dvc.zip
    import calkit.git

    base = Path(wdir or ".").resolve()
    repo = calkit.git.get_repo(wdir)
    root = Path(repo.working_dir).resolve()
    # Every file Git tracks, sorted so a directory's can be found by prefix
    tracked = sorted(
        (root / p).as_posix() for p in repo.git.ls_files("-z").split("\0") if p
    )

    def in_git(path: Path) -> bool:
        posix = path.as_posix()
        n = bisect.bisect_left(tracked, posix)
        if n < len(tracked) and tracked[n] == posix:
            return True
        n = bisect.bisect_left(tracked, posix + "/")
        return n < len(tracked) and tracked[n].startswith(posix + "/")

    def rel(path: Path) -> str:
        return Path(os.path.relpath(path, base)).as_posix()

    problems: list[dict] = []
    # Before DVC's index is built, which these stop
    dvc_yaml_path = base / "dvc.yaml"
    if dvc_yaml_path.is_file():
        with open(dvc_yaml_path) as f:
            dvc_stages = (calkit.ryaml.load(f) or {}).get("stages") or {}
        for found in get_stage_output_dvc_files(dvc_stages, str(base)):
            problems.append(
                dict(
                    path=found["path"],
                    kind="stage-output-dvc-file",
                    stage=found["stage"],
                    dvc_file=found["dvc_file"],
                    store_in=None,
                    message=(
                        f"{found['path']} is made by stage "
                        f"'{found['stage']}', but {found['dvc_file']} tracks "
                        "it too"
                    ),
                )
            )
        if problems:
            return problems
    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir)
    # Cached by DVC, so not to be tracked by Git
    repo_given = dvc_repo is not None
    if dvc_repo is None:
        dvc_repo = get_dvc_repo(wdir)
    try:
        # An output in a tracked directory doesn't stop the index from
        # building, only DVC's runs
        outs_by_path = {
            Path(out.fs_path).resolve(): out for out in dvc_repo.index.outs
        }
        for path, out in sorted(outs_by_path.items()):
            if out.stage.is_data_source or not path.is_relative_to(base):
                continue
            for parent in path.parents:
                parent_out = outs_by_path.get(parent)
                if parent_out is None or not parent_out.stage.is_data_source:
                    continue
                dvc_file = rel(Path(parent_out.stage.path).resolve())
                problems.append(
                    dict(
                        path=rel(path),
                        kind="stage-output-in-dvc-dir",
                        stage=out.stage.addressing,
                        dvc_file=dvc_file,
                        store_in=None,
                        message=(
                            f"{rel(path)} is made by stage "
                            f"'{out.stage.addressing}', but {dvc_file} tracks "
                            f"{rel(parent)}, which contains it; add its other "
                            f"files separately and delete {dvc_file}"
                        ),
                    )
                )
        for out in dvc_repo.index.outs:
            path = Path(out.fs_path).resolve()
            # A project in a subdirectory can share its DVC repo with others
            if not path.is_relative_to(base):
                continue
            if not out.use_cache or not in_git(path):
                continue
            # Files Git tracks in a directory that DVC excludes, e.g., added
            # with 'git add -f', are only in Git, so only the rest are in both
            both_files = None
            if path.is_dir():
                prefix = path.as_posix() + "/"
                n = bisect.bisect_left(tracked, prefix)
                in_dir = list(
                    itertools.takewhile(
                        lambda p: p.startswith(prefix),
                        itertools.islice(tracked, n, None),
                    )
                )
                both_files = [
                    p
                    for p in in_dir
                    if not dvc_repo.dvcignore.is_ignored_file(
                        os.path.join(out.fs_path, os.path.relpath(p, path))
                    )
                ]
                if not both_files:
                    continue
            message = f"{rel(path)} is tracked by both Git and DVC"
            problem: dict[str, Any] = dict(
                path=rel(path),
                kind="both",
                stage=None,
                dvc_file=None,
                store_in="dvc",
                message=message,
            )
            if both_files is not None and len(both_files) < len(in_dir):
                problem["files"] = [rel(Path(p)) for p in both_files]
            if out.stage.is_data_source:
                problem["dvc_file"] = rel(Path(out.stage.path).resolve())
                # Without a stage to say which is right, differing content
                # leaves it to the user
                if out.workspace_status():
                    problem["store_in"] = None
                    problem["message"] = (
                        f"{message}, which differ; move it with 'calkit "
                        f"update path-storage {rel(path)} --to git' or "
                        "'--to dvc'"
                    )
            else:
                problem["stage"] = out.stage.addressing
            problems.append(problem)
        # Declared to be stored in Git, so not to be ignored by it
        in_git_declared = [
            (Path(posix), name)
            for posix, name in get_git_output_paths(
                dvc_repo=dvc_repo, ck_info=ck_info, wdir=wdir
            ).items()
            if Path(posix).exists() and not in_git(Path(posix))
        ]
        ignored_problems: dict[str, dict] = {}
        if in_git_declared:
            ignored = set(
                repo.ignored(
                    *[
                        p.relative_to(root).as_posix()
                        for p, _ in in_git_declared
                    ]
                )
            )
            for path, name in in_git_declared:
                if path.relative_to(root).as_posix() in ignored:
                    ignored_problems[rel(path)] = dict(
                        path=rel(path),
                        kind="ignored",
                        stage=name,
                        dvc_file=None,
                        store_in="git",
                        message=f"{rel(path)} is stored in Git, but Git "
                        "ignores it",
                    )
                    problems.append(ignored_problems[rel(path)])
        # Files in outputs stored in Git that neither Git nor DVC stores
        for unstored in get_unstored_output_files(
            dvc_repo=dvc_repo, ck_info=ck_info, wdir=wdir
        ):
            # An output ignored as a whole is reported as such, with its
            # files, since un-ignoring it can leave some ignored by other
            # rules, e.g., '*.log' in a directory
            if unstored["path"] in ignored_problems:
                ignored_problems[unstored["path"]].update(
                    files=unstored["files"], rules=unstored["rules"]
                )
                continue
            files = unstored["files"]
            files_txt = get_unstored_files_text(files, unstored["rules"])
            n_files_txt = f"{len(files)} file{'s' if len(files) > 1 else ''}"
            problems.append(
                dict(
                    path=unstored["path"],
                    kind="ignored-files",
                    stage=unstored["stage"],
                    dvc_file=None,
                    store_in="git",
                    message=(
                        f"{unstored['path']} is stored in Git, but Git "
                        f"ignores {n_files_txt} in it: {files_txt}"
                    ),
                    files=files,
                    rules=unstored["rules"],
                )
            )
        # Files Git stores in outputs stored in Git that DVC doesn't hash
        for excluded in get_unstored_output_files(
            dvc_repo=dvc_repo, ck_info=ck_info, wdir=wdir, tracked=True
        ):
            files = excluded["files"]
            files_txt = get_unstored_files_text(files, [])
            n_files_txt = f"{len(files)} file{'s' if len(files) > 1 else ''}"
            problems.append(
                dict(
                    path=excluded["path"],
                    kind="excluded-tracked",
                    stage=excluded["stage"],
                    dvc_file=None,
                    store_in=None,
                    message=(
                        f"{excluded['path']} is stored in Git, but Git still "
                        f"tracks {n_files_txt} in it that it and .dvcignore "
                        f"leave out: {files_txt}"
                    ),
                    files=files,
                    rules=excluded["rules"],
                )
            )
    finally:
        if not repo_given:
            dvc_repo.close()
    # Zipped, so tracked by DVC as an archive and not by Git
    for workspace_path in calkit.dvc.zip.get_zip_path_map(wdir):
        path = base / workspace_path
        if in_git(path):
            problems.append(
                dict(
                    path=rel(path),
                    kind="zipped",
                    stage=None,
                    dvc_file=None,
                    store_in="dvc",
                    message=f"{rel(path)} is stored zipped with DVC, but "
                    "Git tracks it too",
                )
            )
    if large_mb is None:
        return problems
    # Large files in Git, leaving out those Git LFS stores
    large = {}
    for posix in tracked:
        path = Path(posix)
        if not path.is_relative_to(base):
            continue
        try:
            size = os.lstat(path).st_size
        except OSError:
            continue
        if size > large_mb * 1024**2:
            large[path.relative_to(root).as_posix()] = (path, size)
    if large:
        attrs = repo.git.check_attr("filter", "--", *large)
        for line in attrs.splitlines():
            git_path, _, value = line.rsplit(": ", 2)
            if value == "lfs":
                large.pop(git_path, None)
    for path, size in large.values():
        problems.append(
            dict(
                path=rel(path),
                kind="large",
                stage=None,
                dvc_file=None,
                store_in=None,
                message=f"{rel(path)} is {size / 1024**2:.0f} MB and tracked "
                f"by Git; consider 'calkit update path-storage {rel(path)} "
                "--to dvc'",
            )
        )
    return problems


def hash_file(path: str) -> dict:
    """Compute MD5 hash and size of a file.

    Returns a dictionary formatted like a DVC lock file entry.
    """
    md5_hash = hashlib.md5()
    size = 0
    with open(path, "rb") as f:
        while chunk := f.read(65536):  # 64KB chunks
            md5_hash.update(chunk)
            size += len(chunk)
    return {
        "path": path,
        "hash": "md5",
        "md5": md5_hash.hexdigest(),
        "size": size,
    }


def get_dvc_ignore_filter(
    path: str,
) -> Callable[..., tuple[list[str], list[str]]] | None:
    """Get DVC's ``.dvcignore`` filter for the DVC repo holding a path.

    The filter takes a folder's absolute path and the names of its folders
    and files, and returns the names DVC doesn't ignore.

    The repo is the nearest folder at or above the path with a ``.dvc``
    folder. Returns ``None`` if there's no such repo, or DVC can't read its
    ignore files, in which case nothing is left out.
    """
    from dvc.fs import LocalFileSystem
    from dvc.ignore import DvcIgnoreFilter

    current = os.path.abspath(path)
    while not os.path.isdir(os.path.join(current, ".dvc")):
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent
    try:
        ignore_filter: Callable[..., tuple[list[str], list[str]]] = (
            DvcIgnoreFilter(LocalFileSystem(), current)
        )
        return ignore_filter
    except Exception as e:
        logger.debug(f"Couldn't read .dvcignore files under {current}: {e}")
        return None


def hash_directory(path: str) -> dict:
    """Compute MD5 hash, total size, and file count of directory.

    Returns a dictionary formatted like a DVC lock file entry.
    Uses DVC's approach: hash each file and combine into directory hash.
    Files the DVC repo's ``.dvcignore`` files exclude are left out, as DVC
    leaves them out, so the hash matches the one DVC records.
    """
    entries = []
    total_size = 0
    num_files = 0
    ignore_filter = get_dvc_ignore_filter(path)
    # Walk directory in sorted order for deterministic results
    for root, dirs, files in os.walk(os.path.abspath(path)):
        if ignore_filter is not None:
            dirs[:], files[:] = ignore_filter(root, dirs, files)
        # Sort directories to ensure consistent walk order
        dirs.sort()
        # Sort files within each directory
        for name in sorted(files):
            file_path = os.path.join(root, name)
            try:
                rel_path = Path(
                    os.path.relpath(file_path, os.path.abspath(path))
                ).as_posix()
                file_info = hash_file(file_path)
                # DVC format: entry with "md5" and "relpath" keys
                entries.append({"md5": file_info["md5"], "relpath": rel_path})
                total_size += file_info["size"]
                num_files += 1
            except Exception:
                continue
    # Compute directory hash from entries sorted by path, as DVC sorts them,
    # which isn't the order they're walked in, e.g., 'a/x' before 'b'
    entries.sort(key=lambda e: e["relpath"])
    # DVC uses json.dumps with sort_keys=True to ensure deterministic output
    dir_hash = hashlib.md5(
        json.dumps(entries, sort_keys=True).encode()
    ).hexdigest()
    return {
        "path": path,
        "hash": "md5",
        "md5": f"{dir_hash}.dir",
        "size": total_size,
        "nfiles": num_files,
    }


def hash_path(path: str) -> dict:
    """Hash a file or directory and return DVC lock file entry."""
    if os.path.isdir(path):
        return hash_directory(path)
    elif os.path.isfile(path):
        return hash_file(path)
    else:
        raise ValueError(f"Path does not exist: {path}")


def _path_item_as_posix(item):
    # Renamed entries are dicts like {"old": ..., "new": ...}.
    if isinstance(item, dict):
        return {k: Path(v).as_posix() for k, v in item.items()}
    return Path(item).as_posix()


def data_status_as_posix(data_status: dict) -> dict:
    """Convert all paths in DVC data status to posix format.

    We skip the ``git`` entry since Git already formats as posix.
    """
    data_status_fmt = {}
    for cat, obj in data_status.items():
        if cat == "git":
            data_status_fmt[cat] = obj
        elif isinstance(obj, list):
            data_status_fmt[cat] = [_path_item_as_posix(p) for p in obj]
        elif isinstance(obj, dict):
            obj_fmt = {}
            for cat2, obj_i in obj.items():
                obj_fmt[cat2] = [_path_item_as_posix(p) for p in obj_i]
            data_status_fmt[cat] = obj_fmt
        else:
            data_status_fmt[cat] = obj
    return data_status_fmt


def status_as_posix(status: dict) -> dict:
    """Convert all paths in repo status to posix format."""
    status_fmt = {}
    for stage_name, st_list in status.items():
        st_list_fmt = []
        for st_dict in st_list:
            if isinstance(st_dict, str):
                st_list_fmt.append(st_dict)
                continue
            st_dict_fmt = {}
            for st_cat, path_st_dict in st_dict.items():
                if not isinstance(path_st_dict, dict):
                    # e.g. {"changed command": "python src/new-script.py"}
                    st_dict_fmt[st_cat] = path_st_dict
                    continue
                path_st_dict_fmt = {}
                for p, st in path_st_dict.items():
                    path_st_dict_fmt[Path(p).as_posix()] = st
                st_dict_fmt[st_cat] = path_st_dict_fmt
            st_list_fmt.append(st_dict_fmt)
        status_fmt[stage_name] = st_list_fmt
    return status_fmt

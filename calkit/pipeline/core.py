"""Pipeline-related functionality."""

import contextlib
import functools
import itertools
import os
import posixpath
import re
import shutil
import sys
import tempfile
import time
import warnings
from collections.abc import Callable, Collection, Iterable, Mapping
from pathlib import Path
from typing import Any

import typer
from pydantic import BaseModel, Field, computed_field, field_validator

import calkit
import calkit.file_parts
from calkit.models.iteration import expand_project_parameters, fill_item_values
from calkit.models.pipeline import (
    AppExportStage,
    InputsFromStageOutputs,
    LatexStage,
    MatlabStage,
    PathOutput,
    Pipeline,
    ShellCommandStage,
    Stage,
    StageIteration,
    StageOutput,
    TypstStage,
    compile_output_template,
    is_flag_and_value,
)


def _coerce_bool(value: object) -> bool:
    """Interpret a raw YAML value the same way the Stage model would.

    ``ck_info`` holds unvalidated YAML, so a quoted ``"false"`` (e.g.
    ``frozen: "false"`` or ``always_run: "false"``) is a truthy string here;
    defer to Pydantic's bool parsing so status filtering matches the compiled
    pipeline's behavior.
    """
    from pydantic import TypeAdapter, ValidationError

    try:
        return TypeAdapter(bool).validate_python(value)
    except ValidationError:
        return bool(value)


def frozen_stage_base_names(
    ck_info: dict | None = None, wdir: str | None = None
) -> set[str]:
    """Return the base names of root pipeline stages marked ``frozen``.

    Shared by the various status paths so frozen stages are consistently
    hidden. Iterated stages use a ``name@param`` key in DVC status, so callers
    should compare against the part before ``@``.
    """
    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir)
    names: set[str] = set()
    stages = ck_info.get("pipeline", {}).get("stages", {})
    if isinstance(stages, dict):
        for name, cfg in stages.items():
            if isinstance(cfg, dict) and _coerce_bool(
                cfg.get("frozen", False)
            ):
                names.add(name)
    return names


def get_downstream_stage_names(
    stage_names: set[str], wdir: str | None = None
) -> set[str]:
    """Base names of stages, plus every stage downstream of them.

    DVC only calls a stage out of date when its own inputs changed, so one
    reading the outputs of an out-of-date stage looks current until that
    stage reruns, though running the pipeline would rebuild it too.

    Read from ``dvc.lock`` where there is one, since its deps and outs are
    concrete, falling back to ``dvc.yaml``.
    """
    names = set(stage_names)
    stages: dict = {}
    for fname in ("dvc.lock", "dvc.yaml"):
        fpath = os.path.join(wdir or ".", fname)
        if os.path.isfile(fpath):
            try:
                with open(fpath, encoding="utf-8") as f:
                    stages = (calkit.ryaml.load(f) or {}).get("stages") or {}
            except Exception:
                stages = {}
            if stages:
                break
    if not stages:
        return names

    def _paths(stage: object, key: str) -> list[str]:
        if not isinstance(stage, dict):
            return []
        out = []
        for item in stage.get(key) or []:
            path = item.get("path") if isinstance(item, dict) else item
            if isinstance(path, str):
                out.append(path.rstrip("/"))
        return out

    producers: dict[str, set[str]] = {}
    for name, stage in stages.items():
        for path in _paths(stage, "outs"):
            producers.setdefault(path, set()).add(get_calkit_stage_name(name))
    # A dep matches an out either way around the directory: a stage writing
    # ``figures`` feeds one reading ``figures/x.png``, and one writing
    # ``figures/x.png`` feeds one reading the whole ``figures`` directory.
    consumers: dict[str, set[str]] = {}
    for name, stage in stages.items():
        base = get_calkit_stage_name(name)
        for dep in _paths(stage, "deps"):
            for out, producer_names in producers.items():
                if (
                    out == dep
                    or dep.startswith(out + "/")
                    or out.startswith(dep + "/")
                ):
                    for producer in producer_names:
                        if producer != base:
                            consumers.setdefault(producer, set()).add(base)
    queue = list(names)
    while queue:
        for consumer in consumers.get(queue.pop(), set()):
            if consumer not in names:
                names.add(consumer)
                queue.append(consumer)
    return names


def frozen_tainted_stage_names(
    ck_info: dict | None = None, wdir: str | None = None
) -> set[str]:
    """Base names of out-of-date frozen stages, plus every stage downstream.

    A frozen stage doesn't re-run when its inputs change, so DVC never calls
    it out of date -- and never calls anything built from its outputs out of
    date either. Nothing in a status report will say so, which is the point
    of naming them here: an answer resting on one of those outputs is
    resting on whatever the stage last happened to produce. One whose deps
    and outs still match ``dvc.lock`` is left out, since it's as current as
    if it weren't frozen.

    Read from ``dvc.lock`` where there is one, since its deps and outs are
    concrete, falling back to ``dvc.yaml``. Names come back without their
    ``@`` expansion, matching :func:`frozen_stage_base_names`.
    """
    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir)
    tainted = frozen_stage_base_names(ck_info=ck_info, wdir=wdir)
    if not tainted:
        return set()
    # One whose deps and outs still match dvc.lock is as current as any
    # other stage, so only one that would be out of date if unfrozen taints;
    # reading just this project's dvc.yaml keeps that cheap
    try:
        import dvc.repo

        dvc_repo = calkit.dvc.get_dvc_repo(wdir)
        try:
            dvc_yaml = os.path.join(os.path.abspath(wdir or "."), "dvc.yaml")
            current: set[str] = set()
            changed: set[str] = set()
            with dvc.repo.lock_repo(dvc_repo):
                for stage in dvc_repo.stage.load_all(path=dvc_yaml):
                    base = get_calkit_stage_name(stage.name)
                    if base not in tainted or not stage.frozen:
                        continue
                    stage.frozen = False
                    if stage.changed():
                        changed.add(base)
                    else:
                        current.add(base)
            tainted -= current - changed
        finally:
            dvc_repo.close()
    except Exception:
        pass
    return get_downstream_stage_names(tainted, wdir=wdir)


class PipelineStatus(BaseModel):
    """Current status of the project pipeline."""

    has_pipeline: bool
    environment_checks: dict[str, dict] = Field(default_factory=dict)
    # When environments aren't checked, what the record of their last checks
    # says instead: when, whether it passed, and whether they've changed since
    environment_states: dict[str, dict] = Field(default_factory=dict)
    cleaned_notebooks: list[str] = Field(default_factory=list)
    stale_stages: dict[str, "StaleStage"] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    # Git-ignored files inside directory inputs of stages that are not
    # currently stale on that input: {stage_name: {input_path: [file, ...]}}.
    # DVC hashes them along with the rest of the directory, but Git doesn't
    # carry them to other machines, so the stage will look stale elsewhere,
    # e.g., in CI. Inputs currently reported as modified are annotated on the
    # StaleStage instead, so the two never overlap.
    ignored_files_in_inputs: dict[str, dict[str, list[str]]] = Field(
        default_factory=dict
    )
    # What each switch environment the pipeline uses picks on this machine,
    # None where it picks nothing
    switches: dict[str, str | None] = Field(default_factory=dict)
    # Stages that can't run on this machine, with why
    gated_stages: dict[str, str] = Field(default_factory=dict)
    # DVC's data status, when asked for, computed alongside the stage status
    # so it reuses that index and those hashes; not part of the output
    dvc_data_status: dict | None = Field(default=None, exclude=True)
    # Likewise for paths tracked where they shouldn't be, from
    # calkit.dvc.get_storage_problems
    storage_problems: list[dict] | None = Field(default=None, exclude=True)

    @field_validator("stale_stages", mode="before")
    @classmethod
    def _coerce_stale_stages(cls, value):
        if not isinstance(value, dict):
            return {}
        coerced = {}
        for stage_name, stage_value in value.items():
            if isinstance(stage_value, StaleStage):
                coerced[stage_name] = stage_value
            else:
                coerced[stage_name] = StaleStage.from_status_data(stage_value)
        return coerced

    @computed_field
    @property
    def stale_stage_names(self) -> list[str]:
        # Pure always-run stages aren't truly stale; surface them via
        # always_run_stage_names instead.
        return [
            name
            for name, stage in self.stale_stages.items()
            if not stage.always_run
            or stage.modified_command
            or stage.unmet_requirements
            or stage.modified_inputs
            or stage.modified_outputs
            or stage.stale_outputs
        ]

    @computed_field
    @property
    def always_run_stage_names(self) -> list[str]:
        # Only list stages whose sole change indicator is always_run; stages
        # that also have real changes are reported under stale_stage_names.
        # Subproject stages are excluded: their always-changed status is a
        # delegation detail, not a user-meaningful always-run stage of the
        # parent project.
        return [
            name
            for name, stage in self.stale_stages.items()
            if stage.always_run
            and not stage.is_subproject
            and not stage.modified_command
            and not stage.unmet_requirements
            and not stage.modified_inputs
            and not stage.modified_outputs
            and not stage.stale_outputs
        ]

    @computed_field
    @property
    def failed_environment_checks(self) -> list[str]:
        return sorted(
            [
                env_name
                for env_name, result in self.environment_checks.items()
                if not result.get("success", False)
            ]
        )

    @computed_field
    @property
    def is_stale(self) -> bool:
        # A stage whose only listed change is "always_run" is not actually
        # stale — it just always re-executes by design. Treat the pipeline
        # as stale only if some stage has real change indicators.
        for stage in self.stale_stages.values():
            if not stage.always_run:
                return True
            if (
                stage.modified_command
                or stage.unmet_requirements
                or stage.modified_inputs
                or stage.modified_outputs
                or stage.stale_outputs
            ):
                return True
        return False


class StaleStage(BaseModel):
    """Structured status information for a stale pipeline stage."""

    raw_status: list | dict | str | None = None
    stale_outputs: list[str] = Field(default_factory=list)
    modified_inputs: list[str] = Field(default_factory=list)
    modified_outputs: list[str] = Field(default_factory=list)
    modified_command: bool = False
    always_run: bool = False
    # Git-ignored files inside modified directory inputs, keyed by the entry
    # in ``modified_inputs``. DVC hashes a directory as a whole, so an ignored
    # file can change the hash without anything showing in Git status; these
    # are the usual suspects when a stage looks stale for no visible reason.
    ignored_files_in_inputs: dict[str, list[str]] = Field(default_factory=dict)
    # True for stages that originate from a subproject (either an individual
    # "{sp}:{stage}" stage or a kept "{sp} (subproject)" wrapper). Subproject
    # wrapper stages are marked always-changed purely as a delegation
    # mechanism, so they should not be advertised as always-run stages of the
    # parent project.
    is_subproject: bool = False
    # App versions its last run had that its requirements no longer allow,
    # e.g., "pandoc 3.1 (needs >=3.8)"
    unmet_requirements: list[str] = Field(default_factory=list)
    # Why the stage can't run on this machine, if it can't; it stays stale
    # here, since running elsewhere is what brings it up to date
    cannot_run_here: str | None = None

    @staticmethod
    def _as_path_list(paths: object) -> list[str]:
        if isinstance(paths, str):
            return [paths]
        if isinstance(paths, list):
            return [str(path) for path in paths]
        return []

    @classmethod
    def _collect_paths(cls, change_group: object) -> list[str]:
        paths = []
        if isinstance(change_group, list):
            for item in change_group:
                paths.extend(cls._collect_paths(item))
            return list(dict.fromkeys(paths))
        if not isinstance(change_group, dict):
            return []
        for key, values in change_group.items():
            # DVC may encode path->change_type, e.g., {"foo.txt": "modified"}
            if isinstance(values, str) and values in {
                "modified",
                "new",
                "deleted",
            }:
                paths.append(str(key))
            else:
                paths.extend(cls._as_path_list(values))
        return list(dict.fromkeys(paths))

    @classmethod
    def _collect_output_paths(
        cls, change_group: object
    ) -> tuple[list[str], list[str]]:
        all_paths = []
        changed_paths = []
        changed_statuses = {"modified"}
        known_statuses = changed_statuses | {
            "new",
            "deleted",
            "not in cache",
            "always changed",
        }
        if isinstance(change_group, list):
            for item in change_group:
                item_all, item_changed = cls._collect_output_paths(item)
                all_paths.extend(item_all)
                changed_paths.extend(item_changed)
            return list(dict.fromkeys(all_paths)), list(
                dict.fromkeys(changed_paths)
            )
        if not isinstance(change_group, dict):
            return [], []
        for key, values in change_group.items():
            if isinstance(values, str) and values in known_statuses:
                path = str(key)
                all_paths.append(path)
                if values in changed_statuses:
                    changed_paths.append(path)
                continue
            if isinstance(values, list):
                listed_paths = [str(path) for path in values]
                if key in known_statuses:
                    all_paths.extend(listed_paths)
                    if key in changed_statuses:
                        changed_paths.extend(listed_paths)
                else:
                    all_paths.extend(listed_paths)
                continue
            item_all, item_changed = cls._collect_output_paths(values)
            all_paths.extend(item_all)
            changed_paths.extend(item_changed)
        return list(dict.fromkeys(all_paths)), list(
            dict.fromkeys(changed_paths)
        )

    @classmethod
    def from_status_data(
        cls,
        status_data: list | dict | str,
        configured_outputs: list[str] | None = None,
        path_prefix: str | None = None,
        is_subproject: bool = False,
        declared_always_run: bool = False,
    ) -> "StaleStage":
        modified_inputs = []
        output_paths = []
        modified_outputs = []
        status_blocks = []
        modified_command = False
        unmet_requirements: list[str] = []
        marker_always_changed = False
        if isinstance(status_data, dict):
            status_blocks = [status_data]
        elif isinstance(status_data, list):
            status_blocks = [
                item for item in status_data if isinstance(item, dict)
            ]
            # DVC may return plain markers like ["changed command"] or
            # ["always changed"], possibly alongside other change blocks.
            if "changed command" in status_data:
                modified_command = True
            if "always changed" in status_data:
                marker_always_changed = True
        elif isinstance(status_data, str):
            modified_command = status_data == "changed command"
            marker_always_changed = status_data == "always changed"
        # DVC emits the "always changed" marker for two unrelated reasons: a
        # stage compiled with always_changed: true (the user set always_run),
        # or a stage that simply has no outputs to track. Only the former is a
        # genuine always-run stage. A never-run, output-less stage must be
        # reported as stale rather than silently hidden as always-run.
        # Subproject wrapper stages carry the marker purely as a delegation
        # mechanism, so they continue to count as always-run.
        always_run = marker_always_changed and (
            declared_always_run or is_subproject
        )
        for block in status_blocks:
            if "changed command" in block:
                changed_command_value = block.get("changed command")
                # Any explicit non-false value indicates the stage command
                # changed and outputs should be considered stale.
                modified_command = modified_command or (
                    changed_command_value is None
                    or changed_command_value is True
                    or bool(changed_command_value)
                )
            modified_inputs.extend(
                cls._collect_paths(
                    block.get("changed deps", block.get("deps", {}))
                )
            )
            unmet_requirements.extend(block.get("unmet requirements", []))
            out_paths, changed_out_paths = cls._collect_output_paths(
                block.get("changed outs", block.get("outs", {}))
            )
            output_paths.extend(out_paths)
            modified_outputs.extend(changed_out_paths)
        modified_inputs = list(dict.fromkeys(modified_inputs))
        output_paths = list(dict.fromkeys(output_paths))
        modified_outputs = list(dict.fromkeys(modified_outputs))
        # Prefix all DVC-reported paths with the subproject directory when
        # viewing status from the parent repo, so all paths are consistently
        # parent-relative.  Use normpath to collapse any "../" segments that
        # arise from cross-subproject deps (e.g. sp + "../shared.txt").
        if path_prefix:

            def _prefix(p: str) -> str:
                return Path(
                    os.path.normpath(os.path.join(path_prefix, p))
                ).as_posix()

            modified_inputs = [_prefix(p) for p in modified_inputs]
            output_paths = [_prefix(p) for p in output_paths]
            modified_outputs = [_prefix(p) for p in modified_outputs]
        configured_outputs = [str(path) for path in (configured_outputs or [])]
        stale_outputs = []
        if modified_inputs or modified_command or unmet_requirements:
            stale_outputs.extend(configured_outputs)
        stale_outputs.extend(
            [path for path in output_paths if path not in modified_outputs]
        )
        # Fallback: if DVC flagged the stage but we couldn't attribute the
        # change to specific paths, mark all configured outputs as stale.
        # Skip the fallback for pure "always_run" stages — they always
        # re-execute by design, not because outputs are out of date.
        if (
            not stale_outputs
            and not modified_outputs
            and configured_outputs
            and not always_run
        ):
            stale_outputs.extend(configured_outputs)
        stale_outputs = list(dict.fromkeys(stale_outputs))
        return cls(
            raw_status=status_data,
            stale_outputs=stale_outputs,
            modified_inputs=modified_inputs,
            modified_outputs=modified_outputs,
            modified_command=modified_command,
            unmet_requirements=unmet_requirements,
            always_run=always_run,
            is_subproject=is_subproject,
        )


def stages_are_similar(stage1: dict, stage2: dict) -> bool:
    """Check if two stage configurations are fundamentally the same.

    Compares stage kind and key parameters to determine if stages represent
    the same operation.

    Parameters
    ----------
    stage1 : dict
        First stage configuration.
    stage2 : dict
        Second stage configuration.

    Returns
    -------
    bool
        True if stages are similar, False otherwise.
    """
    # Different kind means different stage
    if stage1.get("kind") != stage2.get("kind"):
        return False
    kind = stage1.get("kind")
    # For script stages, check script path and args
    if kind in [
        "python-script",
        "julia-script",
        "matlab-script",
        "shell-script",
    ]:
        if stage1.get("script_path") != stage2.get("script_path"):
            return False
        if stage1.get("args", []) != stage2.get("args", []):
            return False
    # For notebook stages
    elif kind == "jupyter-notebook":
        if stage1.get("notebook_path") != stage2.get("notebook_path"):
            return False
    # For documents
    elif kind in ["latex", "quarto", "myst", "typst"]:
        if stage1.get("target_path") != stage2.get("target_path"):
            return False
    # For command stages, check the command
    elif kind in [
        "command",
        "shell-command",
        "matlab-command",
        "julia-command",
    ]:
        if stage1.get("command") != stage2.get("command"):
            return False
    return True


class _NamedRow(dict):
    """A row of a matrix made one table, with the name its item has with
    none left out; see get_iteration_matrix.

    The name is kept apart from the row's values, since any key, e.g.,
    ``_name``, can be an argument's.
    """

    def __init__(self, values: dict, item_name: str):
        super().__init__(values)
        self.item_name = item_name


_TABLE_ITEM_RE = re.compile(r"\$\{item\._arg\d+\.([^}]+)\}")


def _is_table_key(key: str, values: list) -> bool:
    """Whether a matrix key holds the rows of a table-form iteration."""
    return (
        re.fullmatch(r"_arg\d+", key) is not None
        and bool(values)
        and all(isinstance(v, dict) for v in values)
    )


def _name_table_items(
    dvc_stage: dict,
) -> tuple[dict, dict[str, str]]:
    """Name a table-form stage's items by their values.

    DVC names a matrix item after each value, except that a mapping, which
    is what a table row is, is named after its position, e.g.,
    ``stage@_arg00-1`` for the first row and first seed. That says nothing
    about which item is which, so a stage with a table is written as a
    ``foreach`` over items named the way DVC names scalars, with a row
    named by its values, e.g., ``stage@3-_mm-1``.

    Returns the stage as it should be written, and a map from each item's
    DVC matrix name to its new name, so ``dvc.lock`` entries can follow.
    Nothing changes for a stage with no table, or where naming by value
    would be ambiguous.
    """
    from dvc.parsing.interpolate import to_str

    def unnest(obj: Any) -> Any:
        if isinstance(obj, str):
            return _TABLE_ITEM_RE.sub(r"${item.\1}", obj)
        if isinstance(obj, list):
            return [unnest(o) for o in obj]
        if isinstance(obj, dict):
            return {unnest(k): unnest(v) for k, v in obj.items()}
        return obj

    matrix = dvc_stage.get("matrix")
    if not matrix or not any(_is_table_key(k, v) for k, v in matrix.items()):
        return dvc_stage, {}
    body = {k: unnest(v) for k, v in dvc_stage.items() if k != "matrix"}
    # Items of a matrix made one table already have names; see
    # get_iteration_matrix
    rows = matrix.get("_arg0") or []
    if list(matrix) == ["_arg0"] and all(
        isinstance(r, _NamedRow) for r in rows
    ):
        named = {r.item_name: dict(r) for r in rows}
        return {"foreach": named, "do": body}, {}
    items: dict[str, dict] = {}
    renames: dict[str, str] = {}
    keys = list(matrix)
    for combination in itertools.product(
        *[list(enumerate(matrix[k])) for k in keys]
    ):
        item: dict = {}
        old_fragments = []
        new_fragments = []
        for key, (i, value) in zip(keys, combination):
            if _is_table_key(key, matrix[key]):
                old_fragments.append(f"{key}{i}")
                # A mapping value, e.g., a site's, is named by its first
                row = [
                    to_str(next(iter(v.values()), ""))
                    if isinstance(v, dict)
                    else to_str(v)
                    for v in value.values()
                ]
                new_fragments.append("-".join(v for v in row if v))
                for col, v in value.items():
                    if col in item:
                        return dvc_stage, {}
                    item[col] = v
            else:
                old_fragments.append(to_str(value))
                new_fragments.append(to_str(value))
                if key in item:
                    return dvc_stage, {}
                item[key] = value
        name = "-".join(new_fragments)
        if not all(new_fragments) or name in items:
            return dvc_stage, {}
        items[name] = item
        renames["-".join(old_fragments)] = name
    return {"foreach": items, "do": body}, renames


def _get_item_names(matrix: dict[str, list]) -> list[str]:
    """The name of each item of a matrix, in the order DVC crosses them, as
    compiling names them: by their values, or where a table's would be
    ambiguous, as DVC does, e.g., ``_arg01-2``.
    """
    from dvc.parsing.interpolate import to_str

    named, _ = _name_table_items({"matrix": matrix})
    if "foreach" in named:
        return list(named["foreach"])
    keys = list(matrix)
    return [
        "-".join(
            f"{key}{i}" if isinstance(value, (dict, list)) else to_str(value)
            for key, (i, value) in zip(keys, combination)
        )
        for combination in itertools.product(
            *[list(enumerate(matrix[k])) for k in keys]
        )
    ]


class _MappingReference:
    """How a stage refers to an item's mapping value in DVC, e.g., to a
    site's first value as ``{site}`` and to its ``lat`` as ``{site.lat}``.

    Any name a row can have, e.g., ``_path``, refers to its value, so the
    reference keeps nothing under a name a row could use.
    """

    def __init__(self, path: str, keys: list[str]) -> None:
        self.__dict__["__ref__"] = (path, keys)

    def __format__(self, spec: str) -> str:
        path, keys = _get_mapping_ref(self)
        first = f".{keys[0]}" if keys else ""
        return f"${{item.{path}{first}}}"

    def __getattribute__(self, name: str) -> Any:
        if name.startswith("__") and name.endswith("__"):
            return object.__getattribute__(self, name)
        path, keys = _get_mapping_ref(self)
        if keys and name not in keys:
            arg_name = path.rsplit(".", 1)[-1]
            raise AttributeError(f"'{arg_name}' has no '{name}'")
        return f"${{item.{path}.{name}}}"


def _get_mapping_ref(ref: _MappingReference) -> tuple[str, list[str]]:
    """A mapping reference's path in the item and the mapping's keys."""
    path, keys = object.__getattribute__(ref, "__dict__")["__ref__"]
    return str(path), list(keys)


def get_iteration_matrix(
    iterations: list[StageIteration], params: dict | None = None
) -> tuple[dict[str, list], dict[str, Any]]:
    """A stage's iterations as a DVC matrix, and how to refer to each arg
    name's value in an item, to format the stage with, e.g.,
    ``${item._arg1.start}``.

    Each iteration is a key of the matrix, which DVC crosses, unless some
    items are left out, an iteration's values are mappings, or its date
    ranges depend on another's values, none of which DVC can do. Then the
    matrix is one table, ``_arg0``, of the items, each keeping the name it
    has with none left out, as a ``_NamedRow``, so leaving one out
    renames, and reruns, none of the rest. ``params`` are the project's,
    with ranges expanded.
    """
    params = params or {}
    matrix: dict[str, list] = {}
    paths: dict[str, str] = {}
    mapping_keys: dict[str, list[str]] = {}
    dependent = set()
    tuple_keys = set()
    for n, iteration in enumerate(iterations):
        if isinstance(iteration.arg_name, list):
            key = f"_arg{n}"
            tuple_keys.add(key)
            paths |= {name: f"{key}.{name}" for name in iteration.arg_name}
        else:
            key = iteration.arg_name
            paths[key] = key
        if iteration.used_arg_names:
            dependent.add(key)
            matrix[key] = []
            continue
        matrix[key] = iteration.expand_values(params=params)
        values = matrix[key]
        if key not in tuple_keys and values and isinstance(values[0], dict):
            mapping_keys[key] = list(values[0])
    exclusions = [e for it in iterations for e in it.exclusions]
    if not exclusions and not mapping_keys and not dependent:
        return matrix, {
            name: f"${{item.{path}}}" for name, path in paths.items()
        }
    # Crossed one iteration at a time, for those using earlier values
    rows: list[dict] = [{}]
    for iteration, key in zip(iterations, list(matrix)):
        crossed = []
        for row in rows:
            values = (
                iteration.expand_values(params=params, item=row)
                if key in dependent
                else matrix[key]
            )
            for value in values:
                if key in tuple_keys and isinstance(value, dict):
                    crossed.append(row | value)
                else:
                    crossed.append(row | {key: value})
        rows = crossed
    # Named as they are with none left out: crossed, unless DVC can't cross
    # them anyway
    names = _get_item_names(
        {"_arg0": rows} if mapping_keys or dependent else matrix
    )

    def has(row: dict, name: str, value: Any) -> bool:
        if name not in row:
            return False
        own = row[name]
        if isinstance(own, dict):
            own = next(iter(own.values()), None)
        return own == value or str(own) == str(value)

    # Each with its own mappings, or YAML would write them as aliases
    rows = [
        _NamedRow(
            {k: dict(v) if isinstance(v, dict) else v for k, v in row.items()},
            item_name=item_name,
        )
        for row, item_name in zip(rows, names)
        if not any(
            all(has(row, name, value) for name, value in exclusion.items())
            for exclusion in exclusions
        )
    ]
    references: dict[str, Any] = {}
    for name in paths:
        if name in mapping_keys:
            references[name] = _MappingReference(
                f"_arg0.{name}", mapping_keys[name]
            )
        else:
            references[name] = f"${{item._arg0.{name}}}"
    return {"_arg0": rows}, references


def get_iteration_items(
    stage: dict, params: dict | None = None
) -> dict[str, dict]:
    """An iterated stage's items, by the name DVC gives each, and its values.

    The names are those after the stage's in ``stage@item``, from the same
    matrix compiling the stage gives DVC.
    """
    from dvc.parsing.interpolate import to_str

    iterations = [
        StageIteration.model_validate(raw)
        for raw in stage.get("iterate_over") or []
    ]
    matrix, _ = get_iteration_matrix(
        iterations, params=expand_project_parameters(params or {})
    )
    if not matrix:
        return {}
    named, _ = _name_table_items({"matrix": matrix})
    items: dict[str, dict] = named.get("foreach") or {}
    if items:
        return items
    # A table row DVC names by its position
    keys = list(matrix)
    for combination in itertools.product(
        *[list(enumerate(matrix[k])) for k in keys]
    ):
        values: dict = {}
        fragments = []
        for key, (i, value) in zip(keys, combination):
            if isinstance(value, dict):
                fragments.append(f"{key}{i}")
                values |= value
            else:
                fragments.append(to_str(value))
                values[key] = value
        items["-".join(fragments)] = values
    return items


def get_stage_items(
    stage_name: str, stage: dict, params: dict | None = None
) -> dict[str, dict]:
    """A stage, or its items when what it runs in or needs depends on them.

    That's the stage alone, keyed by its name, unless it iterates and its
    ``environment`` or ``requirements`` use its values, e.g.,
    ``environment: "{env}"`` or ``- "{engine}"``, or its script does, when
    it runs in the environment the script declares. Then it's each item,
    keyed by the name DVC runs it under, e.g., ``stage@word``, with those
    values filled in.
    """
    import json

    import calkit.environments.inline

    def check_quoted(obj: Any, field: str) -> None:
        # YAML reads an unquoted {var} as a mapping, {var: null}, which
        # would otherwise pass for, e.g., an app named 'var'
        if isinstance(obj, dict):
            keys = list(obj)
            if (
                len(keys) == 1
                and keys[0] in arg_names
                and obj[keys[0]] is None
            ):
                raise ValueError(
                    f"Stage '{stage_name}' has {{{keys[0]}}} unquoted in its "
                    f"{field}, which YAML reads as a mapping; quote it, "
                    f'e.g., "{{{keys[0]}}}"'
                )
            for value in obj.values():
                check_quoted(value, field)
        elif isinstance(obj, list):
            for value in obj:
                check_quoted(value, field)

    if not stage.get("iterate_over"):
        return {stage_name: stage}
    arg_names = set()
    for raw in stage["iterate_over"]:
        arg_name = raw.get("arg_name") if isinstance(raw, dict) else None
        arg_names |= set(
            arg_name if isinstance(arg_name, list) else [arg_name]
        )
    field_names = ["environment", "requirements"]
    if calkit.environments.inline.get_stage_script_path(stage) is not None:
        field_names.append("script_path")
    fields = {
        field: stage[field]
        for field in field_names
        if stage.get(field) is not None
    }
    for field, value in fields.items():
        check_quoted(value, field)
    used = set(re.findall(r"\{(\w+)[.}]", json.dumps(fields, default=str)))
    if not used & arg_names:
        return {stage_name: stage}
    return {
        f"{stage_name}@{item_name}": dict(stage)
        | fill_item_values(fields, values)
        for item_name, values in get_iteration_items(stage, params).items()
    }


def _rename_lock_entries(
    renames: dict[str, str], wdir: str | None = None
) -> bool:
    """Rename ``dvc.lock`` entries, keeping their order and contents.

    An item that was run under its old name is still up to date under its
    new one, since what it runs, reads, and writes are unchanged.
    """
    lock_fpath = os.path.join(wdir, "dvc.lock") if wdir else "dvc.lock"
    if not renames or not os.path.isfile(lock_fpath):
        return False
    with open(lock_fpath) as f:
        lock = calkit.ryaml.load(f)
    stages = (lock or {}).get("stages") or {}
    if not any(k in stages and v not in stages for k, v in renames.items()):
        return False
    lock["stages"] = {
        renames[k] if k in renames and renames[k] not in stages else k: v
        for k, v in stages.items()
    }
    with open(lock_fpath, "w") as f:
        calkit.ryaml.dump(lock, f)
    return True


def _expand_matrix(input_dict: dict[str, list]) -> list[dict]:
    """Restructure a dictionary with list values into a list of dictionaries,
    where each dictionary represents a permutation of the input dictionary's
    values.
    """
    keys = list(input_dict.keys())
    values = list(input_dict.values())
    # Create all combinations of values using itertools.product
    combinations = itertools.product(*values)
    # Create a list of dictionaries
    list_of_dicts = []
    for combination in combinations:
        list_of_dicts.append(dict(zip(keys, combination)))
    # After expanding the matrix, flatten any nested dictionaries in the result
    # This handles cases where list-of-lists iterations produce dictionaries as
    # values, by concatenating parent and child keys (e.g., "parent.child")
    # so all permutations are represented as flat dictionaries
    return [_flatten_item(item) for item in list_of_dicts]


def _flatten_item(item: dict, prefix: str = "") -> dict:
    """An item's values by their full names, e.g., ``_arg0.site.lat``, as a
    stage refers to them as ``${item._arg0.site.lat}``.
    """
    flat: dict[str, Any] = {}
    for key, value in item.items():
        if isinstance(value, dict):
            flat |= _flatten_item(value, prefix=f"{prefix}{key}.")
        else:
            flat[f"{prefix}{key}"] = value
    return flat


def _expand_matrix_path(path: str, matrix: dict[str, list]) -> list[str]:
    """Get the paths a matrix stage's path takes, one per item."""
    if "${item." not in path:
        return [path]
    # A dict keeps their order while dropping duplicates
    paths: dict[str, None] = {}
    for item in _expand_matrix(matrix):
        item_path = path
        for var_name, var_val in item.items():
            item_path = item_path.replace(
                f"${{item.{var_name}}}", str(var_val)
            )
        paths[item_path] = None
    return list(paths)


def _paths_overlap(a: str, b: str) -> bool:
    """Return True if path `a` and path `b` overlap in the file tree.

    Two paths overlap if they are equal or one is an ancestor directory of the
    other, e.g. ``data/`` overlaps with ``data/file.csv``.
    """
    a = a.rstrip("/")
    b = b.rstrip("/")
    if a == b:
        return True
    return b.startswith(a + "/") or a.startswith(b + "/")


def _expand_dep_excluding_subprojects(
    dep: str,
    isolated_sp_paths: list[str],
    root: str | None = None,
) -> list[str]:
    """Expand a directory dep to avoid traversing into isolated subprojects.

    DVC cannot collect a directory dep that contains a nested DVC repo (i.e.
    an isolated subproject identified by a ``.dvc/`` directory). This function
    walks ``dep``, listing its contents and skipping any isolated subproject
    directory, so the returned paths collectively cover the same files without
    crossing into the subprojects.

    ``root`` is the directory relative to which ``dep`` and ``isolated_sp_paths``
    are expressed (defaults to cwd).
    """
    root_path = Path(root) if root else Path(".")
    dep_path = root_path / dep
    # Resolve once for reliable path comparison
    dep_resolved = dep_path.resolve()
    sp_set = {(root_path / sp).resolve() for sp in isolated_sp_paths}
    nested = [
        sp
        for sp in sp_set
        if sp != dep_resolved and sp.is_relative_to(dep_resolved)
    ]
    if not nested or not dep_path.is_dir():
        return [dep]
    result: list[str] = []

    def _walk(dir_path: Path) -> None:
        try:
            children = sorted(dir_path.iterdir())
        except PermissionError:
            return
        for child in children:
            child_resolved = child.resolve()
            if child_resolved in sp_set:
                # Skip the isolated subproject entirely
                continue
            if child.is_dir() and any(
                sp.is_relative_to(child_resolved) for sp in nested
            ):
                # This directory is an ancestor of an isolated SP; descend
                _walk(child)
            else:
                rel = child.relative_to(root_path)
                suffix = "/" if child.is_dir() else ""
                result.append(rel.as_posix() + suffix)

    _walk(dep_path)
    return result if result else [dep]


# What an isolated subproject's wrapper stage runs, in its directory
SUBPROJECT_WRAPPER_CMD = "calkit dvc repro"


def collapse_dvc_stages(
    stages: dict,
    cmd: str | None = None,
    wdir: str | None = None,
    desc: str | None = None,
) -> dict:
    """Collapse a dict of DVC stages into a single wrapper stage.

    Collects all deps and outs from ``stages``, expands matrix templates, and
    returns a complete DVC stage dict. ``cmd``, ``wdir``, and ``desc`` are
    optional; when provided they are included in the returned dict.

    Rules applied:
    - A dep that tree-overlaps any out is dropped (e.g. a folder dep that
      contains output files would cause a DVC conflict).
    - An out that tree-overlaps any remaining dep is also dropped (covers
      exact-match aliasing and folder/child relationships).
    - Outputs are wrapped with ``{cache: false, persist: true}`` so the parent
      doesn't double-cache files already managed by the subproject's DVC.
    """
    all_outs: set[str] = set()
    all_deps: set[str] = set()
    for stage_cfg in stages.values():
        # A stage iterating over a table is written as a foreach; see
        # _name_table_items
        if "foreach" in stage_cfg:
            foreach = stage_cfg["foreach"]
            replacements = list(
                foreach.values() if isinstance(foreach, dict) else foreach
            )
            # A hand-written foreach over scalars has no named fields
            if not all(isinstance(r, dict) for r in replacements):
                replacements = [{}]
            replacements = [_flatten_item(r) for r in replacements]
            stage_cfg = stage_cfg.get("do", {})
        else:
            matrix = stage_cfg.get("matrix")
            replacements = _expand_matrix(matrix) if matrix else [{}]
        for out in stage_cfg.get("outs", []):
            raw = out if isinstance(out, str) else list(out.keys())[0]
            for r in replacements:
                expanded = raw
                for var, val in r.items():
                    expanded = expanded.replace(f"${{item.{var}}}", str(val))
                all_outs.add(Path(expanded).as_posix())
        for dep in stage_cfg.get("deps", []):
            if not isinstance(dep, str):
                continue
            for r in replacements:
                expanded = dep
                for var, val in r.items():
                    expanded = expanded.replace(f"${{item.{var}}}", str(val))
                all_deps.add(Path(expanded).as_posix())
    external_deps = all_deps - all_outs
    outs_raw = sorted(all_outs)
    # Track whether any dep is dropped because it is a strict folder ancestor
    # of an output (not an exact match — those are already removed by the set
    # subtraction above). When this happens the wrapper cannot fully express
    # the input boundary, so we mark it always_changed.
    # A dep is a strict ancestor of an out when the out path starts with the
    # dep path followed by "/". The reverse (dep inside an output folder) is
    # just a normal internal path drop and does not require always_changed.
    has_ancestor_dep_drop = any(
        o.startswith(d.rstrip("/") + "/")
        for d in external_deps
        for o in outs_raw
    )
    deps = sorted(
        d
        for d in external_deps
        if not any(_paths_overlap(d, o) for o in outs_raw)
    )
    dep_set = set(deps)
    outs = [
        {o: {"cache": False, "persist": True}}
        for o in outs_raw
        if not any(_paths_overlap(o, d) for d in dep_set)
    ]
    stage: dict = {}
    if cmd is not None:
        stage["cmd"] = cmd
    if wdir is not None:
        stage["wdir"] = wdir
    if has_ancestor_dep_drop:
        stage["always_changed"] = True
    stage["deps"] = deps
    stage["outs"] = outs
    if desc is not None:
        stage["desc"] = desc
    return stage


def _status_target_matches(
    target: str,
    display_name: str,
    bare_name: str,
    subproject: str | None,
    stale_stage: StaleStage,
) -> bool:
    """Return True if a status ``target`` selects this stage.

    Because the full DVC status is now computed and filtered locally (rather
    than asking DVC to filter by target), this is where each ``target`` passed
    to :func:`get_status` is resolved against a single stage. A ``target`` may
    be a stage name in any of calkit's forms (``stage``, ``dvc.yaml:stage``,
    ``subproject:stage``, or a whole ``subproject``) or a repo path, which is
    matched against the stage's stale/modified inputs and outputs.

    Iterated/matrix stages use a ``name@param`` key in DVC status, so the base
    name (the part before ``@``) is matched too — targeting the base name
    selects every iteration, consistent with how ``calkit run`` expands matrix
    targets.
    """
    base_name = get_calkit_stage_name(bare_name)
    # Stage-name matching is done against the raw target so it covers all of
    # calkit's stage-target forms as well as DVC's native ``dvc.yaml:stage``
    # and ``<subproject>/dvc.yaml:stage`` forms (the latter is what
    # translate_run_targets emits for inline subprojects).
    stage_aliases = {display_name, bare_name, base_name}
    if subproject is not None:
        subproject_name = Path(subproject).name
        if target in {subproject, subproject_name}:
            return display_name.startswith(
                f"{subproject}:"
            ) or display_name == (f"{subproject} (subproject)")
        stage_aliases |= {
            f"{subproject}:{bare_name}",
            f"{subproject_name}:{bare_name}",
            f"{subproject}:{base_name}",
            f"{subproject_name}:{base_name}",
            f"{subproject}/dvc.yaml:{bare_name}",
            f"{subproject}/dvc.yaml:{base_name}",
        }
    else:
        stage_aliases |= {
            f"dvc.yaml:{bare_name}",
            f"dvc.yaml:{base_name}",
        }
    if target in stage_aliases:
        return True
    # Otherwise treat the target as a repo path and match it against the
    # stage's stale/modified inputs and outputs. A target is path-like if it
    # exists on disk or contains a separator; this keeps root-level paths
    # without separators (e.g. ``data`` or ``out.csv``) selectable, which a
    # separator-only heuristic would miss. A target that looks like a stage
    # selector (contains ``:``) but matched no stage above is not a path.
    if ":" in target and not os.path.exists(target):
        return False
    is_pathlike = os.path.exists(target) or "/" in target or "\\" in target
    if not is_pathlike:
        return False
    norm_target = Path(target).as_posix().rstrip("/")
    candidate_paths = (
        stale_stage.stale_outputs
        + stale_stage.modified_inputs
        + stale_stage.modified_outputs
    )
    return any(_paths_overlap(norm_target, p) for p in candidate_paths)


def get_stage_requirements(
    stage: dict, envs: dict, picks: Mapping[str, str | None] | None = None
) -> list[dict]:
    """The requirements a stage declares, normalized, with those of its
    environments, and of the option ``picks`` says each switch picked.
    """
    import calkit.environments as envs_mod
    from calkit.core import _normalize_requirement

    raw = list(stage.get("requirements") or [])
    env_names = str(stage.get("environment") or "_system").split(
        envs_mod.COMPOSITE_ENV_SEP
    )
    for env_name in env_names:
        raw += (envs.get(env_name) or {}).get("requirements") or []
        picked = (picks or {}).get(env_name)
        if picked:
            picked_env = envs_mod.get_env(picked, envs) or {}
            raw += picked_env.get("requirements") or []
    reqs: dict[str, dict] = {}
    for item in raw:
        req = _normalize_requirement(item)
        reqs.setdefault(calkit.get_requirement_key(req), req)
    return list(reqs.values())


def get_recorded_run(
    stage_name: str, lock_stages: dict, stage_runs: dict
) -> dict | None:
    """The record of what made what ``dvc.lock`` has for a stage, or ``None``
    if it got there some other way.
    """
    import calkit.dvc

    run = stage_runs.get(stage_name)
    locked = lock_stages.get(stage_name)
    if not isinstance(run, dict) or not isinstance(locked, dict):
        return None
    lock_hash = calkit.dvc.stage_lock_hash(locked)
    # What it was marked up to date after is back if that's been undone
    for record in [run, run.get("last_run")]:
        if (
            isinstance(record, dict)
            and record.get("dvc_lock_hash") == lock_hash
        ):
            return record
    return None


def _detect_inputs_to_mark(stage_names: list[str], ck_info: dict) -> bool:
    """Detect these stages' inputs again where they're out of date, as a run
    would, since what's vouched for depends on all the files each reads,
    e.g., one its script now does. Returns whether any were, and raises
    ``ValueError`` if one couldn't be.
    """
    import json

    import calkit.dvc

    locked = calkit.dvc.read_lock_stages()
    runs = calkit.read_stage_runs()
    git_rev, git_dirty = _get_git_state()
    new_runs = {}
    for stage_name in stage_names:
        detect_name = stage_name + DETECT_INPUTS_SUFFIX
        recorded = get_recorded_run(detect_name, locked, runs)
        start_time = calkit.utcnow().isoformat()
        # It reads code rather than running it, and its own inputs are only
        # that, so what makes them isn't run
        if calkit.dvc.run_dvc_command(
            ["repro", "--single-item"]
            + (["--force"] if recorded is None else [])
            + [detect_name]
        ):
            raise ValueError(
                f"Failed to detect inputs of stage '{stage_name}'"
            )
        if recorded is None or calkit.dvc.read_lock_stages().get(
            detect_name
        ) != locked.get(detect_name):
            new_runs[detect_name] = {
                "start_time": start_time,
                "end_time": calkit.utcnow().isoformat(),
                "environment": "_system",
                "git_rev": git_rev,
                "git_dirty": git_dirty,
            }
    if not new_runs:
        return False
    # What was found is now among the inputs of detecting it, which is
    # recorded rather than found again
    to_dvc(ck_info=ck_info, write=True, manage_gitignore=False)
    if calkit.dvc.run_dvc_command(["commit", "--force", "--quiet", *new_runs]):
        raise ValueError("Failed to record found inputs in dvc.lock")
    locked = calkit.dvc.read_lock_stages()
    for detect_name, run in new_runs.items():
        runs[detect_name] = run | {
            "dvc_lock_hash": calkit.dvc.stage_lock_hash(locked[detect_name]),
            "calkit_version": calkit.__version__,
        }
    os.makedirs(os.path.dirname(calkit.STAGE_RUNS_FPATH), exist_ok=True)
    with open(calkit.STAGE_RUNS_FPATH, "w", newline="\n") as f:
        json.dump(dict(sorted(runs.items())), f, indent=2)
        f.write("\n")
    return True


def _get_git_state() -> tuple[str | None, bool | None]:
    """The commit checked out, and whether there's more than it here."""
    try:
        repo = calkit.git.get_repo()
        return repo.head.commit.hexsha, repo.is_dirty(untracked_files=True)
    except Exception:
        return None, None


def mark_stages_reproduced(
    names: list[str], attestation: dict, ck_info: dict | None = None
) -> tuple[dict[str, dict], dict[str, list[str]], list[str]]:
    """Record stages' outputs as what their current definitions and inputs
    make, on someone's word rather than by running them.

    A name can be one item of an iterated stage, e.g., ``stage@item``, and
    otherwise covers all of its items. ``attestation`` says who vouches for
    them, when, and why. It's recorded where each stage's run would be, with
    what was out of date when they did, any earlier ones since the stage last
    ran, and the last recorded run. Running a stage again replaces it all.
    The inputs of one with ``detect_inputs`` are detected first.

    Returns the record for each stage or item marked, the outputs missing
    for each one left out, since there's nothing to vouch for, and those
    already up to date. Raises ``ValueError``, marking nothing, if one isn't
    there or is missing inputs, if none have outputs here, or if recording
    any of them fails.
    """
    import json

    import calkit.dvc
    import calkit.dvc.zip
    import calkit.markdown
    import calkit.notebooks
    from calkit.cli import warn
    from calkit.models.iteration import fill_item_values

    if ck_info is None:
        ck_info = calkit.load_calkit_info()
    # With the stages Markdown files declare
    expanded = calkit.markdown.expand_ck_info(ck_info).ck_info
    stages = expanded.get("pipeline", {}).get("stages", {})
    base_names = list(
        dict.fromkeys(
            # The one detecting a stage's inputs isn't one to vouch for
            n if n.endswith(DETECT_INPUTS_SUFFIX) else get_calkit_stage_name(n)
            for n in names
        )
    )
    for base_name in base_names:
        if base_name not in stages:
            raise ValueError(f"Stage '{base_name}' not found in calkit.yaml")
        for field, why in [
            ("always_run", "always runs"),
            ("frozen", "is frozen, so is never out of date"),
        ]:
            if stages[base_name].get(field):
                raise ValueError(f"Stage '{base_name}' {why}")

    # Compiles the pipeline and checks environments, whose locks stages
    # depend on, as a run would
    def check_status() -> PipelineStatus:
        status = get_status(ck_info=ck_info, targets=base_names)
        if status.errors:
            raise ValueError("; ".join(status.errors))
        if status.failed_environment_checks:
            raise ValueError(
                "Failed to check environments, which stages depend on: "
                + ", ".join(status.failed_environment_checks)
            )
        return status

    status = check_status()
    # One that can't run here is still to match its environment, which only
    # those that can have had checked
    gated = {get_calkit_stage_name(n) for n in status.gated_stages}
    gated &= set(base_names)
    env_checks: dict[str, dict] = {}
    if gated:
        try:
            env_checks = calkit.environments.check_all_in_pipeline(
                ck_info=ck_info, targets=sorted(gated), docker_required=False
            )
        except Exception as e:
            warn(f"Couldn't check environments: {e}")
    unchecked = [n for n, c in env_checks.items() if not c.get("success")]
    if unchecked:
        warn(
            f"Couldn't check environment {', '.join(unchecked)} here, so any "
            "change to it will only be noticed where it can be"
        )
    # Then compiled again with what was found
    if _detect_inputs_to_mark(
        [n for n in base_names if stages[n].get("detect_inputs")], ck_info
    ) or any(not c.get("cached") for c in env_checks.values()):
        status = check_status()

    def get_path(dvc_path: str) -> str:
        return Path(os.path.relpath(dvc_path)).as_posix()

    def get_definition(stage_name: str) -> dict[str, Any]:
        # With an item's values filled in
        stage: dict[str, Any] = stages[get_calkit_stage_name(stage_name)]
        item_name = get_shown_stage_name(stage_name).partition("@")[2]
        if not item_name:
            return stage
        items = get_iteration_items(stage, params=expanded.get("parameters"))
        filled: dict[str, Any] = fill_item_values(
            stage, items.get(item_name) or {}
        )
        return filled

    def exists(path: str) -> bool:
        # An empty folder holds nothing to vouch for
        return os.path.isfile(path) or (
            os.path.isdir(path) and any(files for _, _, files in os.walk(path))
        )

    lock_path = "dvc.lock"
    with calkit.dvc.get_dvc_repo() as dvc_repo:
        dvc_stages = {
            stage.name: stage
            for stage in dvc_repo.index.stages
            if get_calkit_stage_name(getattr(stage, "name", None) or "")
            in base_names
            and not stage.name.endswith(DETECT_INPUTS_SUFFIX)
            # Not a subproject's
            and get_path(stage.dvcfile.path) == "dvc.yaml"
        }
        selected = []
        for name in names:
            found = [
                n
                for n in dvc_stages
                if name
                in (n, get_shown_stage_name(n), get_calkit_stage_name(n))
            ]
            if not found:
                base_name, _, item_name = name.partition("@")
                raise ValueError(
                    f"Stage '{base_name}' has no item '{item_name}'"
                    if item_name
                    else f"Stage '{base_name}' has nothing to run"
                )
            selected += [n for n in found if n not in selected]
        locked = calkit.dvc.read_lock_stages()
        runs = calkit.read_stage_runs()
        recorded = {n: get_recorded_run(n, locked, runs) for n in selected}
        current = [
            n
            for n in selected
            if get_shown_stage_name(n) not in status.stale_stages
            and recorded[n] is not None
        ]
        to_mark = [n for n in selected if n not in current]
        if not to_mark:
            return {}, {}, current
        # A notebook saved with its outputs from running all of it has what
        # the copies a run keeps would
        copies: dict[str, list[str]] = {}
        job_logs: list[str] = []
        missing: dict[str, list[str]] = {}
        for stage_name in to_mark:
            stage = get_definition(stage_name)
            out_paths = [
                get_path(o.fs_path) for o in dvc_stages[stage_name].outs
            ]
            if stage.get("kind") == "jupyter-notebook":
                copies[stage_name] = calkit.notebooks.get_copies_to_make(
                    stage["notebook_path"],
                    out_paths,
                    has_cell_outputs=bool(stage.get("cell_outputs")),
                )
            gone = [
                p
                for p in out_paths
                if not exists(p) and p not in copies.get(stage_name, [])
            ]
            # Calkit adds a scheduler job's log to its outputs, which one run
            # some other way, e.g., before it was a stage, doesn't have
            log_paths = [
                p for p in gone if p.startswith(".calkit/scheduler/logs/")
            ]
            if len(log_paths) < len(out_paths):
                gone = [p for p in gone if p not in log_paths]
            if gone:
                missing[stage_name] = gone
            else:
                job_logs += log_paths
        to_mark = [n for n in to_mark if n not in missing]
        if not to_mark:
            raise ValueError(
                f"No outputs here to vouch for from {', '.join(names)}; "
                "missing "
                + ", ".join(p for gone in missing.values() for p in gone)
            )
        missing_inputs = []
        # Including any in a folder that DVC tracks on their own
        unpulled = [
            path
            for data in dvc_repo.index.stages
            if data.is_data_source
            for out in data.outs
            if not os.path.exists(path := get_path(out.fs_path))
        ]
        for stage_name in to_mark:
            gone_inputs: list[str] = []
            for dep in dvc_stages[stage_name].deps:
                path = get_path(dep.fs_path)
                if not os.path.exists(path):
                    gone_inputs.append(path)
                gone_inputs += [
                    p for p in unpulled if p.startswith(path + "/")
                ]
            if gone_inputs:
                missing_inputs.append(
                    f"{get_shown_stage_name(stage_name)} is missing "
                    + ", ".join(calkit.file_parts.describe(gone_inputs))
                    + (
                        ", which describes an environment that couldn't be "
                        "checked here; mark it where that can be"
                        if unchecked
                        and any(
                            p.startswith(".calkit/env-locks/")
                            for p in gone_inputs
                        )
                        else ""
                    )
                )
        if missing_inputs:
            raise ValueError("; ".join(missing_inputs))
        git_rev, git_dirty = _get_git_state()
        # All are recorded or none are, with what Git has staged, since an
        # output DVC stores is taken out of it
        copies = {n: c for n, c in copies.items() if n in to_mark and c}
        to_restore = [lock_path, calkit.STAGE_RUNS_FPATH]
        to_restore += [p for paths in copies.values() for p in paths]
        to_restore += job_logs
        try:
            to_restore.append(str(calkit.git.get_repo().index.path))
        except Exception:
            pass
        before = {
            path: Path(path).read_bytes() if os.path.isfile(path) else None
            for path in to_restore
        }
        try:
            for stage_name, copy_paths in copies.items():
                calkit.notebooks.save_executed_copies(
                    get_definition(stage_name)["notebook_path"], copy_paths
                )
            for path in job_logs:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", newline="\n") as f:
                    f.write(
                        "No log, since this was marked up to date rather "
                        "than run\n"
                    )
            # DVC won't save an output Git tracks
            for untracked in calkit.dvc.untrack_cached_stage_outputs(
                {
                    n: {
                        "outs": [
                            {get_path(o.fs_path): {"cache": o.use_cache}}
                            for o in dvc_stages[n].outs
                        ]
                    }
                    for n in to_mark
                }
            ):
                warn(
                    f"Stopped tracking {untracked['path']} with Git, since "
                    f"stage '{untracked['stage']}' stores it with DVC"
                )
            # Kept out of the run cache, or DVC would later bring these
            # outputs back as if a run had made them
            with dvc_repo.scm_context(quiet=True):
                for stage_name in to_mark:
                    calkit.dvc.commit_path(
                        dvc_repo, stage_name, allow_missing=False
                    )
            marked = {}
            new_locked = calkit.dvc.read_lock_stages()
            for stage_name in to_mark:
                stale = status.stale_stages.get(
                    get_shown_stage_name(stage_name)
                )
                overrode: dict[str, Any] = {}
                previous = recorded[stage_name] or runs.get(stage_name)
                if not isinstance(previous, dict):
                    previous = {}
                if stage_name not in locked:
                    overrode["never_run"] = True
                elif recorded[stage_name] is None:
                    # What dvc.lock had got there with no run or word
                    overrode["unrecorded_changes"] = True
                if stale is not None and stage_name in locked:
                    if stale.modified_command:
                        overrode["modified_command"] = True
                    for field in ["modified_inputs", "modified_outputs"]:
                        if values := getattr(stale, field):
                            overrode[field] = values
                if stale is not None and stale.unmet_requirements:
                    overrode["unmet_requirements"] = stale.unmet_requirements
                record: dict[str, Any] = {"attestation": dict(attestation)}
                if overrode:
                    record["attestation"]["overrode"] = overrode
                record |= {
                    "git_rev": git_rev,
                    "git_dirty": git_dirty,
                    "dvc_lock_hash": calkit.dvc.stage_lock_hash(
                        new_locked[stage_name]
                    ),
                    "calkit_version": calkit.__version__,
                }
                last_run: Any = previous
                if previous.get("attestation"):
                    record["earlier_attestations"] = [
                        *(previous.get("earlier_attestations") or []),
                        previous["attestation"],
                    ]
                    last_run = previous.get("last_run")
                if last_run:
                    record["last_run"] = last_run
                runs[stage_name] = marked[stage_name] = record
            os.makedirs(
                os.path.dirname(calkit.STAGE_RUNS_FPATH), exist_ok=True
            )
            with open(calkit.STAGE_RUNS_FPATH, "w", newline="\n") as f:
                json.dump(dict(sorted(runs.items())), f, indent=2)
                f.write("\n")
        except BaseException as e:
            for path, content in before.items():
                # Never written through a link to DVC's cache
                if os.path.lexists(path):
                    os.remove(path)
                if content is not None:
                    Path(path).write_bytes(content)
            # E.g., Ctrl+C, which hashing large outputs leaves time for
            if not isinstance(e, Exception):
                raise
            raise ValueError(f"Couldn't record the stages: {e}") from e
        # What's pushed of an output stored as a zip is the zip
        to_zip = []
        for stage_name in to_mark:
            stage = get_definition(stage_name)
            to_zip += [
                posixpath.normpath(
                    posixpath.join(stage.get("wdir") or ".", out["path"])
                )
                for out in stage.get("outputs") or []
                if isinstance(out, dict) and out.get("storage") == "dvc-zip"
            ]
        # Checking status leaves what Git ignores and what's zipped to a run
        try:
            to_dvc(ck_info=ck_info, write=True)
            calkit.dvc.zip.sync_some(to_zip, direction="to-zip")
        except Exception as e:
            warn(f"Couldn't set up how outputs are stored: {e}")
    calkit.environments.stage_calkit_files(
        extra_paths=[lock_path]
        + [
            os.path.join(stages[n].get("wdir") or "", DETECTED_INPUTS_DIR)
            for n in base_names
        ]
    )
    return marked, missing, current


def describe_attestation(run: dict) -> str | None:
    """Who marked a stage up to date without running it, when, and why, from
    the record kept where its run would be, or ``None`` if it was run.
    """
    attestation = run.get("attestation")
    if not isinstance(attestation, dict):
        return None
    by = attestation.get("by") or {}
    text = "Marked up to date without being run, by "
    text += str(by.get("name") or by.get("email") or "someone")
    if attestation.get("date"):
        text += f" on {str(attestation['date'])[:10]}"
    if attestation.get("notes"):
        text += f": {attestation['notes']}"
    if n_earlier := len(run.get("earlier_attestations") or []):
        text += f" (marked {n_earlier + 1} times since it last ran)"
    return text


def get_unmet_run_requirements(
    ck_info: dict, stage_runs: dict | None = None
) -> dict[str, list[str]]:
    """Stages whose last run had an app version or MATLAB release their
    requirements no longer allow, with what it had and what's needed, e.g.,
    ``pandoc 3.1 (needs >=3.8)``, keyed by the names their runs are
    recorded under.

    An app is judged only if its run recorded its version, and Calkit by
    the version every run records. It's only by what the project's files
    say, so this answers the same on any machine.
    """
    if stage_runs is None:
        try:
            stage_runs = calkit.read_stage_runs()
        except ValueError:
            return {}
    envs = ck_info.get("environments") or {}
    stages = ck_info.get("pipeline", {}).get("stages", {})
    items: dict[str, dict[str, dict]] = {}
    unmet: dict[str, list[str]] = {}
    for run_name, run in stage_runs.items():
        # Detecting a stage's inputs doesn't need what running it does
        parsed = parse_generated_stage_name(run_name)
        if parsed is not None and parsed[1] is None:
            continue
        base_name = get_calkit_stage_name(run_name)
        stage = stages.get(base_name)
        if not isinstance(stage, dict) or stage.get("frozen"):
            continue
        if not isinstance(run, dict):
            continue
        # One marked up to date is judged by its last run, besides what was
        # overridden
        overridden: list[str] = []
        if isinstance(run.get("attestation"), dict):
            for attestation in [
                *(run.get("earlier_attestations") or []),
                run["attestation"],
            ]:
                overridden += (attestation.get("overrode") or {}).get(
                    "unmet_requirements"
                ) or []
            run = run.get("last_run") or {}
        found = run.get("requirements")
        if not isinstance(found, dict):
            found = {}
        if base_name not in items:
            items[base_name] = get_stage_items(
                base_name, stage, params=ck_info.get("parameters")
            )
        item = items[base_name].get(get_shown_stage_name(run_name)) or items[
            base_name
        ].get(base_name, stage)
        # The options its switches picked, as its record names them
        recorded_env = run.get("environment")
        picks: dict[str, str] = {}
        if isinstance(recorded_env, dict):
            switch = recorded_env.get("switch")
            if isinstance(switch, dict):
                picks = switch
            elif isinstance(switch, str):
                picks = {str(recorded_env.get("name")): switch}
        problems = []
        apps = found.get("apps") or {}
        ran_release = (found.get("matlab") or {}).get("release")
        for req in get_stage_requirements(item, envs, picks):
            if req["kind"] == "matlab" and req.get("release") and ran_release:
                # An invalid one is reported when requirements are checked
                try:
                    if not calkit.matlab.release_matches(
                        ran_release, req["release"]
                    ):
                        needed = calkit.matlab.format_release_spec(
                            req["release"]
                        )
                        problems.append(
                            f"MATLAB {ran_release} (needs {needed})"
                        )
                except ValueError:
                    pass
                continue
            spec = req.get("version_spec")
            # Calkit's own is what every run records
            version = (
                run.get("calkit_version")
                if req["name"] == "calkit"
                else apps.get(req["name"])
            )
            if (
                req["kind"] != "app"
                or not spec
                or not isinstance(version, str)
            ):
                continue
            try:
                meets = calkit.version_meets(version, spec)
            except ValueError:
                # An invalid spec is reported when requirements are checked
                continue
            if meets is False:
                problems.append(f"{req['name']} {version} (needs {spec})")
        problems = [p for p in problems if p not in overridden]
        if problems:
            unmet[run_name] = problems
    return unmet


# Where to go for requirements a stage needs that this machine doesn't meet
REQUIREMENTS_FIX_HINT = "see 'calkit check reqs'"


def get_implied_font_requirements(stage: dict, declared: list) -> list:
    """Get a requirement for the font a stage draws in, if what it draws
    names one, e.g., a Mermaid diagram in its frontmatter, and the stage
    doesn't already require it.

    One of the project's ``declared`` requirements with the font's name is
    used, e.g., one with the files to install it from, and otherwise the
    font is found by its family name.
    """
    from calkit.core import _normalize_requirement
    from calkit.export import get_mermaid_font_family

    def get_font_reqs(reqs: list) -> list[dict]:
        """Get the font requirements of a list, normalized."""
        normalized = []
        for req in reqs:
            try:
                req = _normalize_requirement(req)
            except ValueError:
                continue
            if req["kind"] == "font":
                normalized.append(req)
        return normalized

    if stage.get("kind") != "mermaid-export":
        return []
    stage_dir = stage.get("wdir") or ""
    source_path = stage.get("source_path")
    config_path = stage.get("config_path")
    # An iterated stage's are only known per item
    if (
        not isinstance(source_path, str)
        or "{" in f"{source_path}{config_path}"
    ):
        return []
    family = get_mermaid_font_family(
        os.path.join(stage_dir, source_path),
        os.path.join(stage_dir, config_path) if config_path else None,
    )
    if family is None:
        return []
    if any(
        req["name"].casefold() == family.casefold()
        for req in get_font_reqs(stage.get("requirements") or [])
    ):
        return []
    for req in get_font_reqs(declared):
        if req["name"].casefold() == family.casefold():
            return [req]
    return [{"kind": "font", "name": family}]


def _get_stage_env_names(stage: dict) -> list[str]:
    """The names of the environments a stage runs in, outer first."""
    import calkit.environments as envs_mod
    import calkit.environments.inline

    # A script's own environment is named by its path
    script_path = calkit.environments.inline.get_stage_script_path(stage)
    if script_path is not None:
        return [script_path]
    return str(stage.get("environment") or "_system").split(
        envs_mod.COMPOSITE_ENV_SEP
    )


def _resolve_stage_envs(
    stage: dict,
    env_names: list[str],
    envs: dict,
    picks: dict[str, str | None],
) -> tuple[
    list[tuple[str, dict]],
    list[tuple[str, dict, str, dict]],
    str | None,
    bool,
]:
    """The environments a stage runs in, with what their switches pick.

    Returns them, the machine locks of their switches, as the switch, its
    lock environment, and what it picks, why they can't be resolved, if
    they can't, and whether that's an error. ``picks`` keeps what each
    switch picks, so it's resolved once.
    """
    import calkit.environments as envs_mod

    resolved: list[tuple[str, dict]] = []
    reason = None
    is_error = False
    switch_locks: list[tuple[str, dict, str, dict]] = []
    for env_name in dict.fromkeys(env_names):
        env = envs.get(env_name)
        if env is None:
            continue
        resolved.append((env_name, env))
        if env.get("kind") != envs_mod.SWITCH_KIND:
            continue
        try:
            if env_name not in picks:
                picks[env_name] = envs_mod.resolve_switch(env_name, envs)
            picked = picks[env_name]
        except ValueError as e:
            reason, is_error = str(e), True
            break
        if picked is None:
            reason = envs_mod.describe_switch_no_match(env_name, env)
            break
        resolved.append((picked, (envs_mod.get_env(picked, envs) or {})))
        if env.get("lock"):
            switch_locks.append(
                (
                    env_name,
                    envs_mod.switch_machine_lock_env(env),
                    picked,
                    (envs_mod.get_env(picked, envs) or {}),
                )
            )
    # A kind that runs an app here does so whatever machine it names
    if stage.get("kind") in envs_mod.STAGE_KIND_APPS:
        resolved = [
            (n, env) for n, env in resolved if not envs_mod.runs_elsewhere(env)
        ]
    return resolved, switch_locks, reason, is_error


def _get_stage_machine(
    resolved: list[tuple[str, dict]],
) -> tuple[str | None, dict, str | None]:
    """The other machine a stage runs on, which a remote outer environment
    names, if any, as its environment name and definition, and why it
    can't be reached, if it can't."""
    import calkit.environments as envs_mod

    machine_name = None
    machine: dict = {}
    for env_name, env in resolved:
        if not envs_mod.runs_elsewhere(env):
            continue
        if env.get("kind") == "system" and not env.get("host"):
            # Named by its ID alone, so there's no reaching it
            return (
                machine_name,
                machine,
                (
                    f"environment '{env_name}' is the machine with ID "
                    f"{env.get('machine_id')!r}, which isn't this one, "
                    "and has no 'host' to reach it from here"
                ),
            )
        machine_name, machine = env_name, env
    return machine_name, machine, None


def get_stage_machines(ck_info: dict) -> dict[str, tuple[str, dict]]:
    """The other machine each stage runs on, where that's another one, as
    its environment name and definition, keyed by stage, or by item of an
    iterated one, as DVC names them. Frozen stages are left out."""
    envs = ck_info.get("environments", {})
    stages = ck_info.get("pipeline", {}).get("stages", {})
    picks: dict[str, str | None] = {}
    machines: dict[str, tuple[str, dict]] = {}
    for stage_name, stage in stages.items():
        if not isinstance(stage, dict):
            continue
        items = get_stage_items(
            stage_name, stage, params=ck_info.get("parameters")
        )
        for name, item in items.items():
            if item.get("frozen"):
                continue
            resolved, _, _, _ = _resolve_stage_envs(
                item, _get_stage_env_names(item), envs, picks
            )
            machine_name, machine, _ = _get_stage_machine(resolved)
            if machine_name is not None:
                machines[name] = (machine_name, machine)
    return machines


def get_waiting_finder(ck_info: dict) -> Callable[..., Any]:
    """Get a function that finds the stages that can't run because they need
    an output that a stage that can't run hasn't made, and the stages after
    those.

    It takes the stages that can't run themselves, as the two mappings
    :func:`get_gated_stages` returns, and returns two more like them, with
    those waiting on them, and what each is waiting on, including those
    ``offered`` their requirements. An iterated stage is named as a whole if
    all its items wait on the same stages, or else each item that waits is.
    With ``stage_names``, only those stages are looked at.

    What's in the project is only looked up once, so it can be called again
    as stages' requirements are met, but not once their outputs change.
    """
    from calkit.dvc import SKIP_REQUESTED

    stages = ck_info.get("pipeline", {}).get("stages", {})
    # What a stage runs is needed like any other input
    script_fields = ("script_path", "notebook_path", "target_path")

    def paths(items: list, wdir: str | None) -> list[str]:
        """The literal paths among a stage's inputs or outputs, relative to
        the project."""
        out = []
        for item in items:
            path = item.get("path") if isinstance(item, dict) else item
            if not isinstance(path, str):
                continue
            path = posixpath.join(wdir or "", Path(path).as_posix())
            if "{" not in path:
                out.append(posixpath.normpath(path))
        return out

    # What stages finding paths need and make isn't all in their definitions,
    # and each item of an iterated one can differ, by the names those have
    # compiled, which are gated as shown
    compiled = stages
    try:
        compiled = expand_found_paths(ck_info)["pipeline"]["stages"]
    except (KeyError, ValueError):
        # Said when it's compiled
        pass

    # The compiled stages each stage or item is, by the name it's shown as
    compiled_names: dict[str, list[str]] = {}
    # Those detecting a stage's inputs, by its name
    detect_names: dict[str, str] = {}
    for compiled_name in compiled:
        shown_name = get_shown_stage_name(compiled_name)
        base_name = get_calkit_stage_name(compiled_name)
        if parse_generated_stage_name(compiled_name) == (base_name, None):
            detect_names[base_name] = compiled_name
            continue
        for name in {shown_name, base_name}:
            compiled_names.setdefault(name, []).append(compiled_name)

    @functools.cache
    def iteration_items(compiled_name: str) -> dict[str, dict]:
        stage = compiled[compiled_name]
        if not stage.get("iterate_over"):
            return {}
        return get_iteration_items(stage, params=ck_info.get("parameters"))

    def get_definitions(name: str) -> list[tuple[str, str | None]]:
        """The compiled stages that a stage, or an item of one, is, each with
        the item if it's only that one of them."""
        if name in compiled_names:
            return [(n, None) for n in compiled_names[name]]
        stage_name, _, item_name = name.partition("@")
        return [(n, item_name) for n in compiled_names.get(stage_name, [])]

    @functools.cache
    def get_missing(skipped: str, listed: bool = False) -> list[str]:
        """The literal paths a skipped stage, or item of one, would make that
        aren't there. With ``listed``, so are any files listing more of them,
        without which what else it makes isn't known."""
        found = []
        for compiled_name, item_name in get_definitions(skipped):
            stage = compiled[compiled_name]
            outputs = [
                o
                for o in stage.get("outputs") or []
                if listed or not is_list_file(o)
            ]
            # Skipped as a whole, so every item's outputs are missing
            all_values = [
                values
                for this_name, values in iteration_items(compiled_name).items()
                if item_name in (None, this_name)
            ]
            for values in all_values or [{}]:
                found += paths(
                    fill_item_values(outputs, values), stage.get("wdir")
                )
        return [path for path in found if not os.path.exists(path)]

    def get_folders(path: str) -> list[str]:
        """The folders a path is in, up to the project's."""
        folders = [f.as_posix() for f in Path(path).parents]
        # The project isn't in one outside of it
        return folders[:-1] if path.startswith("../") else folders

    def find(
        gated: dict[str, str],
        errors: dict[str, str],
        stage_names: Iterable[str] | None = None,
        offered: Iterable[str] = (),
    ) -> tuple[dict[str, str], dict[str, str], dict[str, set[str]]]:
        # What skipped stages haven't made, by its path, by each folder it's
        # in, and by the stage that makes it, each with the skipped stages
        # and one of their outputs
        missing_outputs: dict[str, dict[str, str]] = {}
        missing_within: dict[str, dict[str, str]] = {}
        missing_from: dict[str, dict[str, str]] = {}
        gated, errors = dict(gated), dict(errors)
        waiting: dict[str, dict[str, str]] = {}

        def add_missing(skipped: str) -> None:
            for path in get_missing(skipped):
                missing_outputs.setdefault(path, {})[skipped] = path
                for folder in get_folders(path):
                    missing_within.setdefault(folder, {}).setdefault(
                        skipped, path
                    )
            for path in get_missing(skipped, listed=True):
                missing_from.setdefault(skipped.split("@")[0], {}).setdefault(
                    skipped, path
                )

        def get_missing_outputs(
            inputs: list, wdir: str | None
        ) -> dict[str, str]:
            """Skipped stages that haven't made these inputs, and an output
            of each that's needed, in the inputs' order."""
            found: dict[str, str] = {}
            for item in inputs:
                needed = []
                for path in paths([item], wdir):
                    needed += [
                        missing_outputs.get(path),
                        missing_within.get(path),
                    ]
                    needed += [
                        missing_outputs.get(f) for f in get_folders(path)
                    ]
                source = (
                    str(item.get("from_stage_outputs") or "")
                    if isinstance(item, dict)
                    else ""
                )
                source_stage, _, source_item = source.partition("@")
                if source and not source_item:
                    needed.append(missing_from.get(source))
                elif source:
                    # One item's outputs can be named, like 'stage@item',
                    # which may be skipped on its own or with its stage
                    needed += [
                        {upstream: path}
                        for upstream in (source, source_stage)
                        if upstream in gated or upstream in errors
                        for path in get_missing(source, listed=True)[:1]
                    ]
                for upstreams in needed:
                    for upstream, path in (upstreams or {}).items():
                        found.setdefault(upstream, path)
            return found

        def get_needs(
            compiled_name: str, values: dict | None = None
        ) -> dict[str, str]:
            """What a compiled stage, or its item with these values, lacks
            that skipped stages make."""
            stage = compiled[compiled_name]
            inputs = list(stage.get("inputs") or [])
            inputs += [stage[f] for f in script_fields if stage.get(f)]
            return get_missing_outputs(
                fill_item_values(inputs, values) if values else inputs,
                stage.get("wdir"),
            )

        def add(name: str, needs: dict[str, str]) -> None:
            upstream, output = next(iter(needs.items()))
            waiting[name] = needs
            why = (
                "is skipped"
                if gated.get(upstream) == SKIP_REQUESTED
                else "can't run here"
            )
            (errors if upstream in errors else gated)[name] = (
                f"it needs '{output}' from stage '{upstream}', which {why} "
                "and hasn't made it; if it was made elsewhere, 'calkit pull' "
                "gets it"
            )
            add_missing(name)

        def is_skipped(name: str) -> bool:
            return name in gated or name in errors

        def add_waiting(compiled_name: str) -> bool:
            """Add a compiled stage, or its items, if they wait, returning
            whether any do that weren't known to."""
            name = get_shown_stage_name(compiled_name)
            needs = get_needs(compiled_name)
            items = iteration_items(compiled_name)
            if needs or not items:
                if needs:
                    add(name, needs)
                return bool(needs)
            # An iterated stage's items can each need a different one
            items = {
                f"{name}@{item_name}": values
                for item_name, values in items.items()
            }
            by_item = {
                item: item_needs
                for item, values in items.items()
                if not is_skipped(item)
                and (item_needs := get_needs(compiled_name, values))
            }
            if not by_item:
                return False
            first = set(next(iter(by_item.values())))
            if len(by_item) == len(items) and all(
                set(item_needs) == first for item_needs in by_item.values()
            ):
                add(name, next(iter(by_item.values())))
                return True
            for item, item_needs in by_item.items():
                add(item, item_needs)
            # One item can need what another makes
            for item, values in items.items():
                if not is_skipped(item) and (
                    item_needs := get_needs(compiled_name, values)
                ):
                    add(item, item_needs)
            return True

        for name in [*gated, *errors]:
            add_missing(name)
        given = {*gated, *errors}
        if not given:
            return {}, {}, {}
        base_names = (
            None
            if stage_names is None
            else {get_calkit_stage_name(name) for name in stage_names}
        )
        candidates = []
        for compiled_name, stage in compiled.items():
            base_name = get_calkit_stage_name(compiled_name)
            if stage.get("frozen") or (
                base_names is not None and base_name not in base_names
            ):
                continue
            candidates.append(
                (compiled_name, get_shown_stage_name(compiled_name), base_name)
            )
        added = True
        while added:
            added = False
            for compiled_name, shown_name, base_name in candidates:
                if not is_skipped(shown_name) and not is_skipped(base_name):
                    added = add_waiting(compiled_name) or added
        # What each is waiting on, once every skipped stage is known,
        # including those offered their requirements, which need these too
        blocked_by = {}
        for name in {*waiting, *(n for n in offered if is_skipped(n))}:
            needs: dict[str, str] = {}
            for compiled_name, item_name in get_definitions(name):
                needs |= get_needs(compiled_name)
                for this_name, values in iteration_items(
                    compiled_name
                ).items():
                    if item_name in (None, this_name):
                        needs |= get_needs(compiled_name, values)
            # Its inputs are detected first
            if name in detect_names:
                needs |= get_needs(detect_names[name])
            needs.pop(name, None)
            if needs:
                blocked_by[name] = set(needs)
        return (
            {n: r for n, r in gated.items() if n not in given},
            {n: r for n, r in errors.items() if n not in given},
            blocked_by,
        )

    return find


def get_gated_stages(
    ck_info: dict,
    stage_names: list[str] | set[str] | None = None,
    interactive: bool | None = None,
    system_info: dict | None = None,
    remote: bool = True,
    manual: bool = True,
    requirements_by_stage: dict[str, list] | None = None,
    blocked_by: dict[str, set[str]] | None = None,
    failed_environments: dict[str, str] | None = None,
    checked: dict[str, str | None] | None = None,
    machines_by_stage: dict[str, tuple[str, dict]] | None = None,
    unreachable: set[str] | None = None,
    waiting: bool = True,
) -> tuple[dict[str, str], dict[str, str]]:
    """Stages that can't run on this machine, with the reason for each.

    Returns two mappings. The first is stages the project says can't run
    here: a requirement of the stage or of an environment it uses isn't
    met where it would run, a switch it uses picks nothing here, or a
    machine it locks isn't this one. The second is stages that can't run
    because something is wrong, e.g., their machine can't be reached, or
    an app an environment they use is built with, e.g., Conda, isn't
    installed. Both are skipped, keeping their outputs, but only the first
    is expected.

    Requirements are only checked here, never prompted for or installed,
    and anything the checks print goes to stderr, keeping stdout for,
    e.g., ``calkit status --json``. ``interactive`` only decides whether
    connecting to a machine may prompt. Without ``remote``, nothing is
    checked on another machine, which would take connecting to it. Without
    ``manual``, nobody is there to do a manual step, so those can't run.

    Each stage skipped only for requirements this machine doesn't meet,
    i.e., not also for a machine lock, is added to ``requirements_by_stage``
    with its own and its environments' requirements, which may be offered
    later, e.g., by ``calkit run`` for a stage it would run, as is each
    skipped for an app its environments are built with, with those apps.
    Each of those, and each stage skipped for an output a skipped stage
    hasn't made, that needs such an output is added to ``blocked_by`` with
    those stages.

    ``failed_environments`` maps environments that failed their check to a
    reason, which a stage using one is skipped for, as for a requirement.

    ``checked`` keeps what each requirement checked here came to, as for
    :func:`calkit.check_requirements`, so another call with it, e.g., to
    retry reaching machines, doesn't check or print them again.

    Each stage that runs on another machine is added to
    ``machines_by_stage`` with that machine's environment name and
    definition, whether or not it's skipped, and each skipped because that
    machine can't be reached is added to ``unreachable``.

    Without ``waiting``, stages that could run but for needing what one of
    these hasn't made are left out, for a caller to find, and find again as
    requirements are met, with :func:`get_waiting_finder`.
    """
    import json
    import subprocess

    import calkit.environments as envs_mod

    if interactive is None:
        from calkit.core import is_tty

        interactive = is_tty()
    envs = ck_info.get("environments", {})
    stages = ck_info.get("pipeline", {}).get("stages", {})
    # An item of an iterated stage, e.g., one being retried, is checked
    # with its stage, which is otherwise what these name
    requested = set(stage_names) if stage_names is not None else set()
    if stage_names is not None:
        stage_names = {get_calkit_stage_name(name) for name in stage_names}
    gated: dict[str, str] = {}
    errors: dict[str, str] = {}
    cache: dict[str, tuple[str | None, bool]] = {}
    # Each requirement checked here, so one many stages share is checked once
    if checked is None:
        checked = {}
    # Which apply wherever a stage runs here
    project_requirements = calkit.get_requirements(ck_info)
    # What each switch picks, resolved once
    picks: dict[str, str | None] = {}
    # The apps that can export each kind
    from calkit.export import exporters

    apps: dict[str, list] = {}
    for exporter in exporters():
        apps.setdefault(exporter.kind, []).append(exporter)

    def check(key: Any, func: Any) -> tuple[str | None, bool]:
        """Memoize a check, returning its problem and whether it's an error."""
        key = json.dumps(key, default=str)
        if key not in cache:
            with contextlib.redirect_stdout(sys.stderr):
                cache[key] = func()
        return cache[key]

    def reach(machine_name: str, machine: dict) -> Any:
        """Get a workspace for a machine, set up to answer without a prompt."""
        import calkit.workspace as workspace

        machine = dict(machine)
        for field in workspace.CONNECTION_FIELDS:
            if isinstance(machine.get(field), str):
                machine[field] = workspace.expand_with_prompts(
                    machine[field],
                    interactive=interactive,
                    described_as=(
                        f"environment '{machine_name}' "
                        f"{field.replace('_', ' ')}"
                    ),
                )
        ws = workspace.Workspace.from_env(
            env=machine, env_name=machine_name, ck_info=ck_info
        )
        # A cluster's login node may ask for a second factor, which a shared
        # connection gets past rather than a key
        if machine.get("kind") in ("slurm", "pbs"):
            return workspace.ensure_ssh_host(ws, interactive=interactive)
        return workspace.ensure_reachable(ws, interactive=interactive)

    def machine_requirements(env: dict) -> list:
        """An env's requirements, plus its scheduler when that's here."""
        from calkit.cli.scheduler import _BINARIES, _mock_enabled

        requirements = list(env.get("requirements") or [])
        kind = env.get("kind")
        if (
            kind in _BINARIES
            and not _mock_enabled()
            and envs_mod.host_is_local(env.get("host") or "localhost")
        ):
            requirements.append(_BINARIES[kind]["submit"])
        return requirements

    def find_requirements_problem(
        requirements: list, machine_name: str | None, machine: dict
    ) -> tuple[str | None, bool]:
        """Why these requirements can't be met where the stage runs."""
        nonlocal system_info
        # A machine with nothing to check isn't connected to
        if not requirements:
            return None, False
        if machine_name is not None:
            import calkit.workspace as workspace

            try:
                ws = reach(machine_name, machine)
            except (ValueError, subprocess.CalledProcessError) as e:
                host = machine.get("host")
                return f"can't reach host '{host}': {e}", True
            try:
                workspace.check_requirements(ws, requirements)
            except (ValueError, subprocess.CalledProcessError) as e:
                return str(e), False
            return None, False
        if system_info is None:
            system_info = calkit.get_system_info(
                apps=calkit.get_version_checked_app_names(
                    ck_info, stage_names=stage_names
                ),
                all_apps=False,
            )
        try:
            calkit.check_requirements(
                requirements=requirements,
                interactive=False,
                system_info=system_info,
                checked=checked,
            )
        except ValueError as e:
            from calkit.core import _normalize_requirement

            # A machine property can't be installed, but the rest may be
            kinds = [
                _normalize_requirement(r)["kind"]
                for r in requirements
                if checked.get(calkit.get_requirement_key(r))
            ]
            property_kinds = calkit.system_property_requirement_kinds()
            if kinds and not any(k in property_kinds for k in kinds):
                return f"{e}; {REQUIREMENTS_FIX_HINT}", False
            return str(e), False
        return None, False

    def lock_problem(
        lock_name: str, lock_env: dict, machine_name: str, machine: dict
    ) -> tuple[str | None, bool]:
        """Why a machine lock rules this one out, if it does."""
        if lock_env.get("relock") == "auto" or not lock_env.get("lock"):
            return None, False
        try:
            if envs_mod.read_system_env_lock(lock_name, lock_env) is None:
                # The first check here writes it
                return None, False
            info = envs_mod.picked_machine_info(
                machine_name, machine, ck_info, lock=lock_env.get("lock")
            )
            mismatch = envs_mod.system_env_lock_mismatch(
                env_name=lock_name, env=lock_env, system_info=info
            )
        except (ValueError, subprocess.CalledProcessError) as e:
            return f"environment '{lock_name}': {e}", True
        if not mismatch:
            return None, False
        props = ", ".join(
            f"{prop} {d['locked']!r} there, {d['actual']!r} here"
            for prop, d in sorted(mismatch.items())
        )
        return (
            f"environment '{lock_name}' is locked to another machine "
            f"({props}); to make this machine the one its results come "
            f"from, run 'calkit update env -n {lock_name} --lock'"
        ), False

    # An iterated stage whose environment or requirements depend on its
    # values is gated an item at a time
    targets: dict[str, dict] = {}
    for stage_name, stage in stages.items():
        if stage_names is not None and stage_name not in stage_names:
            continue
        items = get_stage_items(
            stage_name, stage, params=ck_info.get("parameters")
        )
        # Only the items named, unless the stage is
        named = {k for k in requested if k.startswith(stage_name + "@")}
        if named and stage_name not in requested:
            items = {k: v for k, v in items.items() if k in named} or items
        targets |= items
    for name, stage in targets.items():
        if stage.get("frozen"):
            continue
        if not manual and stage.get("kind") == "manual-step":
            gated[name] = f"needs a manual step: {stage.get('message')}"
            continue
        # An environment other than the system's says what it needs itself,
        # and a kind that implies its app is offered it below
        if (
            stage.get("kind") in apps
            and stage.get("kind") not in envs_mod.STAGE_KIND_APPS
            and str(stage.get("environment") or "_system") == "_system"
        ):
            candidates = apps[stage["kind"]]
            if all(e.find_executable() is None for e in candidates):
                source = stage.get("source_path")
                gated[name] = (
                    f"needs {' or '.join(e.app for e in candidates)} "
                    f"installed to export {source}"
                )
                continue
        env_names = _get_stage_env_names(stage)
        failed = [e for e in env_names if e in (failed_environments or {})]
        if failed:
            gated[name] = (failed_environments or {})[failed[0]]
            continue
        resolved, switch_locks, reason, is_error = _resolve_stage_envs(
            stage, env_names, envs, picks
        )
        machine_name, machine, machine_reason = _get_stage_machine(resolved)
        reason = reason or machine_reason
        if machine_name is not None and machines_by_stage is not None:
            machines_by_stage[name] = (machine_name, machine)
        if machine_name is not None and not remote and reason is None:
            continue
        # Requirements that, once met here, would let the stage run
        unmet = None
        if reason is None:
            requirements = list(stage.get("requirements") or [])
            for _, env in resolved:
                requirements += machine_requirements(env)
            # Fonts are only checked here
            if machine_name is None:
                requirements += get_implied_font_requirements(
                    stage, project_requirements
                )
            reason, is_error = check(
                ["requirements", machine_name, requirements],
                lambda: find_requirements_problem(
                    requirements, machine_name, machine
                ),
            )
            # Only connecting to another machine fails rather than finding
            # what it lacks
            if (
                is_error
                and machine_name is not None
                and unreachable is not None
            ):
                unreachable.add(name)
            if reason is not None and not is_error and machine_name is None:
                unmet = requirements
            # A machine that is only described here could run its stages
            # from here if Calkit knew how to reach it
            local_machines = [
                n
                for n, env in resolved
                if env.get("kind") in ("system", "slurm", "pbs")
                and not env.get("host")
                and machine_requirements(env)
            ]
            if (
                reason is not None
                and not is_error
                and machine_name is None
                and local_machines
                and check(
                    ["requirements", None, dict(resolved)[local_machines[0]]],
                    lambda: find_requirements_problem(
                        machine_requirements(
                            dict(resolved)[local_machines[0]]
                        ),
                        None,
                        {},
                    ),
                )[0]
                is not None
            ):
                reason += (
                    f"; giving environment '{local_machines[0]}' a 'host' "
                    "would let its stages run there from here over SSH"
                )
        # The apps its environments are built with, e.g., Conda, and the one
        # its kind runs, e.g., Word, are offered like declared requirements,
        # but lacking one is something wrong rather than the project saying
        # the stage can't run here, so it's the reason only if nothing else,
        # e.g., a lock, is
        implied_reason = None
        if reason is None or unmet is not None:
            implied = envs_mod.get_implied_requirements(
                stage, resolved, project_requirements
            )
            stage_app = envs_mod.get_implied_stage_app(
                stage, resolved, project_requirements
            )
            implied_apps = list(
                dict.fromkeys(
                    list(implied.values()) + ([stage_app] if stage_app else [])
                )
            )
            if implied_apps and (
                check(
                    ["requirements", None, implied_apps],
                    lambda: find_requirements_problem(implied_apps, None, {}),
                )[0]
                is not None
            ):
                unmet = (unmet or []) + implied_apps
                implied_envs = dict(resolved)
                missing = [
                    envs_mod.describe_missing_app(
                        env_name, app, implied_envs.get(env_name) or {}
                    )
                    for env_name, app in implied.items()
                    if checked.get(calkit.get_requirement_key(app))
                ]
                if stage_app and checked.get(
                    calkit.get_requirement_key(stage_app)
                ):
                    missing.append(
                        f"{stage.get('kind')} stages need {stage_app}, "
                        "which isn't installed"
                    )
                implied_reason = "; ".join(missing + [REQUIREMENTS_FIX_HINT])
        # Locks are checked for a stage that only lacks requirements too,
        # since meeting them wouldn't let it run if a lock rules it out
        wants_unmet = unmet is not None and requirements_by_stage is not None
        if reason is None or wants_unmet:
            locks = [
                (n, env, n, env)
                for n, env in resolved
                if env.get("kind") == "system"
            ] + switch_locks
            for lock_name, lock_env, m_name, m_env in locks:
                lock_reason, lock_is_error = check(
                    ["lock", lock_name],
                    lambda: lock_problem(lock_name, lock_env, m_name, m_env),
                )
                if lock_reason is not None:
                    unmet = None
                    if reason is None:
                        reason, is_error = lock_reason, lock_is_error
                    break
        if reason is None and implied_reason is not None:
            reason, is_error = implied_reason, True
        if unmet is not None and requirements_by_stage is not None:
            requirements_by_stage[name] = unmet
        if reason is not None:
            (errors if is_error else gated)[name] = reason
    if waiting and (gated or errors):
        waiting_gated, waiting_errors, blocked = get_waiting_finder(ck_info)(
            gated,
            errors,
            stage_names=stage_names,
            offered=requirements_by_stage or {},
        )
        gated |= waiting_gated
        errors |= waiting_errors
        if blocked_by is not None:
            blocked_by.update(blocked)
    return gated, errors


def get_status(
    ck_info: dict | None = None,
    targets: list[str] | None = None,
    wdir: str | None = None,
    check_environments: bool = True,
    clean_notebooks: bool = True,
    preprocess_stages: bool = True,
    compile_to_dvc: bool = True,
    force_env_check: bool = False,
    with_data_status: bool = False,
    with_storage_problems: bool = False,
    quiet_environment_checks: bool = False,
    progress: Callable[[str], None] | None = None,
    start_docker: Callable[[], None] | None = None,
) -> PipelineStatus:
    """Get pipeline status after optional prep checks.

    This can compile the Calkit pipeline to DVC, letting stages write the
    files they read that aren't kept in the project as it does, clean
    notebook outputs, check pipeline environments, then query DVC for
    out-of-date stages.
    With ``with_data_status``, DVC's data status is attached as well, left
    None if it fails so the caller can ask again and report why.
    ``progress`` is told what's being done as each step starts.
    ``start_docker`` is called when a stage needs Docker and it isn't
    ready, e.g., to offer to start it, and raises ``DockerNotReadyError``
    if it still isn't.
    """

    def step(text: str) -> None:
        if progress is not None:
            progress(text)

    def check_envs(docker_required: bool) -> dict:
        return calkit.environments.check_all_in_pipeline(
            ck_info=ck_info,
            targets=targets,
            force=force_env_check,
            skip_stages=list(result["gated_stages"]),
            quiet=quiet_environment_checks,
            progress=progress,
            docker_required=docker_required,
        )

    import calkit.docker
    import calkit.environments
    import calkit.latex
    import calkit.markdown

    prev_cwd = os.getcwd()
    if wdir is not None:
        os.chdir(wdir)
    try:
        if ck_info is None:
            ck_info = calkit.load_calkit_info()
        has_pipeline = bool(ck_info.get("pipeline", {}).get("stages", {}))
        has_pipeline = has_pipeline or os.path.isfile("dvc.yaml")
        has_subprojects = bool(ck_info.get("subprojects"))
        result: dict[str, Any] = {
            "has_pipeline": has_pipeline or has_subprojects,
            "environment_checks": {},
            "cleaned_notebooks": [],
            "stale_stages": {},
            "errors": [],
        }
        if not has_pipeline and not has_subprojects:
            return PipelineStatus.model_validate(result)
        # Environment checking and status filtering both read stages and
        # environments straight off this dict, so markdown stages have to
        # become ordinary ones before either runs.
        try:
            ck_info = calkit.markdown.expand_ck_info(ck_info).ck_info
        except Exception as e:
            result["errors"].append(
                f"Failed to read document stages: {e.__class__.__name__}: {e}"
            )
            return PipelineStatus.model_validate(result)
        environments = ck_info.get("environments", {})
        for stage in ck_info.get("pipeline", {}).get("stages", {}).values():
            names = str(stage.get("environment") or "").split(
                calkit.environments.COMPOSITE_ENV_SEP
            )
            for name in names:
                env = environments.get(name) or {}
                if env.get(
                    "kind"
                ) != calkit.environments.SWITCH_KIND or name in result.get(
                    "switches", {}
                ):
                    continue
                try:
                    result.setdefault("switches", {})[name] = (
                        calkit.environments.resolve_switch(name, environments)
                    )
                except ValueError as e:
                    result["errors"].append(str(e))
                    return PipelineStatus.model_validate(result)
        if check_environments:
            step("Checking environments")
            try:
                # Run often, e.g., by an editor, so it doesn't connect to
                # other machines; 'calkit run' checks those
                gated, gate_errors = get_gated_stages(
                    ck_info,
                    stage_names=get_stages_to_gate(targets),
                    interactive=False,
                    remote=False,
                )
                result["gated_stages"] = gated | gate_errors

                try:
                    env_checks = check_envs(docker_required=True)
                except calkit.docker.DockerNotReadyError:
                    # Docker not running doesn't make anything stale, so
                    # without it only the environments that need it fail
                    ready = False
                    if start_docker is not None:
                        try:
                            start_docker()
                            ready = True
                        except calkit.docker.DockerNotReadyError:
                            pass
                    env_checks = check_envs(docker_required=ready)
                result["environment_checks"] = env_checks
            except Exception as e:
                result["errors"].append(
                    "Failed to check pipeline environments: "
                    f"{e.__class__.__name__}: {e}"
                )
                return PipelineStatus.model_validate(result)
            failed_env_checks = [
                env_name
                for env_name, info in env_checks.items()
                if not info.get("success", False)
            ]
            if failed_env_checks:
                return PipelineStatus.model_validate(result)
        else:
            # For every environment, since a target may be an output or a
            # 'dvc.yaml:stage' name, which only the status filter below
            # resolves to stages
            try:
                result["environment_states"] = (
                    calkit.environments.get_cached_env_states(ck_info=ck_info)
                )
            except Exception as e:
                result["errors"].append(
                    "Failed to read environment check records: "
                    f"{e.__class__.__name__}: {e}"
                )
        if compile_to_dvc and (
            ck_info.get("pipeline", {}).get("stages", {})
            or ck_info.get("subprojects")
        ):
            step("Compiling pipeline")
            try:
                to_dvc(
                    ck_info=ck_info,
                    write=True,
                    manage_gitignore=False,
                    preprocess_stages=preprocess_stages,
                )
            except Exception as e:
                result["errors"].append(
                    f"Failed to compile pipeline: {e.__class__.__name__}: {e}"
                )
                return PipelineStatus.model_validate(result)
        if clean_notebooks and ck_info.get("pipeline", {}).get("stages", {}):
            step("Cleaning notebooks")
            try:
                cleaned = calkit.notebooks.clean_all_in_pipeline(
                    ck_info=ck_info
                )
                result["cleaned_notebooks"] = cleaned
            except Exception as e:
                result["errors"].append(
                    "Failed to clean notebooks in pipeline: "
                    f"{e.__class__.__name__}: {e}"
                )
                return PipelineStatus.model_validate(result)
        import dvc.repo
        from dvc.exceptions import NotDvcRepoError
        from dvc.lock import LockError

        # Without checking an env, a spec edited since it was locked leaves
        # the lock as it was, so DVC can't see it, but the stages using the
        # env are stale all the same; a check relocks it, which DVC sees
        changed_specs: dict[str, str] = {}
        for env_name, state in result.get("environment_states", {}).items():
            env = environments.get(env_name)
            if state.get("spec_changed") and env is not None:
                lock_path = calkit.environments.get_env_lock_fpath(
                    env=env, env_name=env_name, for_dvc=True
                )
                changed_specs[Path(str(lock_path)).as_posix()] = Path(
                    os.path.expandvars(env["path"])
                ).as_posix()
        unmet_run_requirements = get_unmet_run_requirements(
            calkit.markdown.expand_ck_info(ck_info).ck_info
        )
        # The outputs of each stage DVC has, by name, which for an item of an
        # iterated stage calkit.yaml doesn't give
        dvc_stage_outs: dict[str, list[str]] = {}
        dvc_repo = None
        try:
            dvc_repo = calkit.dvc.get_dvc_repo()
            # calkit.dvc.core installs a filter on dvc.repo.status that drops
            # the noisy frozen-stage warning, so the call here stays quiet.
            # Ask DVC for the complete stale set, then filter locally.
            # DVC's own target filtering can miss stale propagation from
            # isolated subprojects, which makes targeted status disagree with
            # the full-project status view.
            # Held across all of these so DVC builds its index and hashes
            # each path once, rather than dropping them between calls
            dvc_data_status = None
            storage_problems = None
            with (
                dvc.repo.lock_repo(dvc_repo),
                calkit.dvc.memoized_hashes(),
            ):
                step("Finding stale stages")
                raw_status = dvc_repo.status()
                dvc_out_paths = [
                    Path(os.path.relpath(out.fs_path)).as_posix()
                    for out in dvc_repo.index.outs
                ]
                for stage in dvc_repo.index.stages if changed_specs else []:
                    for dep in [] if stage.frozen else stage.deps:
                        if not dep.is_in_repo:
                            continue
                        spec_path = changed_specs.get(
                            Path(os.path.relpath(dep.fs_path)).as_posix()
                        )
                        if spec_path is not None:
                            raw_status.setdefault(stage.addressing, []).append(
                                {"changed deps": {spec_path: "modified"}}
                            )
                # A run with an app version its requirements no longer allow
                # is stale too, which DVC can't see, since versions aren't
                # inputs
                for stage in dvc_repo.index.stages:
                    dvc_stage_outs[stage.addressing] = [
                        Path(os.path.relpath(out.fs_path)).as_posix()
                        for out in stage.outs
                    ]
                for run_name, unmet in unmet_run_requirements.items():
                    if run_name in dvc_stage_outs:
                        raw_status.setdefault(run_name, []).append(
                            {"unmet requirements": unmet}
                        )
                if with_storage_problems:
                    step("Checking where files are stored")
                    try:
                        storage_problems = calkit.dvc.get_storage_problems(
                            dvc_repo=dvc_repo, ck_info=ck_info
                        )
                    except Exception:
                        pass
                # Last, since switching to HEAD to diff against it drops the
                # workspace index
                if with_data_status:
                    step("Getting DVC status")
                    try:
                        dvc_data_status = dict(dvc_repo.data_status())
                    except Exception:
                        pass
            raw_status = calkit.dvc.status_as_posix(raw_status)
        except LockError:
            # Another DVC process is holding the repo lock---most often a
            # long-running `dvc pull`/`push` or a concurrent `calkit run`. We
            # genuinely cannot compute status until it releases, so state what
            # is running plainly rather than surfacing an alarming error (e.g.
            # to the VS Code extension's status poller). The recorded PID is
            # the holder's if the repo lock is what we failed on, but DVC
            # releases that lock while a stage's command runs, so the failure
            # may be on the stage's own paths instead, with this process's
            # PID left in the file. We've already chdir'd into wdir above, so
            # read the lock from the cwd rather than re-joining the (possibly
            # relative) wdir.
            holder = calkit.dvc.get_dvc_lock_holder()
            # While a stage's command runs, DVC holds only the stage's paths
            runs = (
                [] if holder else calkit.dvc.get_running_pipeline_processes()
            )
            if holder is not None and holder.get("cmd"):
                result["errors"].append(
                    f"A DVC process is in progress (PID {holder['pid']}: "
                    f"{holder['cmd']}). Status will be available once it "
                    "finishes."
                )
            elif runs:
                described = "; ".join(
                    f"PID {run['pid']}: {run['cmd']}" for run in runs
                )
                what = (
                    "A pipeline run is"
                    if len(runs) == 1
                    else f"{len(runs)} pipeline runs are"
                )
                result["errors"].append(
                    f"{what} in progress ({described}). Status will be "
                    "available once "
                    + ("it finishes." if len(runs) == 1 else "they finish.")
                )
            else:
                result["errors"].append(
                    "Another DVC process is holding the lock (a run or pull "
                    "may be in progress). Status will be available once it "
                    "finishes."
                )
            return PipelineStatus.model_validate(result)
        except NotDvcRepoError as e:
            # Nothing can be stale in a pipeline that gives DVC nothing,
            # e.g., a project with no pipeline
            stages_for_dvc = None
            if os.path.isfile("dvc.yaml"):
                with open("dvc.yaml") as f:
                    stages_for_dvc = (calkit.ryaml.load(f) or {}).get("stages")
            if stages_for_dvc or ck_info.get("subprojects"):
                result["errors"].append(
                    "Failed to get pipeline status from DVC: "
                    f"{e.__class__.__name__}: {e}"
                )
                return PipelineStatus.model_validate(result)
            raw_status = {}
            dvc_out_paths = []
            dvc_data_status = None
            storage_problems = None
        except Exception as e:
            result["errors"].append(
                "Failed to get pipeline status from DVC: "
                f"{e.__class__.__name__}: {e}"
            )
            return PipelineStatus.model_validate(result)
        # Isolated subprojects appear in the parent status as wrapper stages
        # named after the subproject directory (e.g., "dvc.yaml:sub1"). When
        # a wrapper stage is stale, replace it with the individual stale stages
        # from the subproject's own DVC so the user sees {sp}:stage_name detail.
        sp_by_stage_name: dict[str, str] = {}
        isolated_sp_paths: set[str] = set()
        for sp_cfg in ck_info.get("subprojects", []):
            if not isinstance(sp_cfg, dict) or not sp_cfg.get("path"):
                continue
            sp = Path(sp_cfg["path"]).as_posix()
            if os.path.isdir(os.path.join(sp, ".dvc")):
                sp_by_stage_name[Path(sp).name] = sp
                isolated_sp_paths.add(sp)
        # Root-level stage keys have the form "stage_name" (no dvc.yaml: prefix).
        stale_wrapper_keys = [
            k
            for k in list(raw_status.keys())
            if (k.split("dvc.yaml:", 1)[-1] if "dvc.yaml:" in k else k)
            in sp_by_stage_name
        ]
        for wrapper_key in stale_wrapper_keys:
            bare_wrapper = (
                wrapper_key.split("dvc.yaml:", 1)[1]
                if "dvc.yaml:" in wrapper_key
                else wrapper_key
            )
            sp = sp_by_stage_name[bare_wrapper]
            try:
                sp_dvc_repo = calkit.dvc.get_dvc_repo(sp)
                sp_raw_status = sp_dvc_repo.status()
                sp_raw_status = calkit.dvc.status_as_posix(sp_raw_status)
            except Exception:
                sp_raw_status = {}
            if sp_raw_status:
                # Sub-project has its own stale stages: replace the wrapper key
                # with individual stage keys so the user sees {sp}:stage_name.
                del raw_status[wrapper_key]
                sp_is_isolated = os.path.isdir(os.path.join(sp, ".dvc"))
                for k, v in sp_raw_status.items():
                    # For isolated subprojects the DVC repo is rooted at sp, so
                    # keys are sp-relative and need the sp/ prefix.
                    # For inline subprojects the DVC repo is the parent root, so
                    # keys already contain the sp path (e.g. "sub1/dvc.yaml:…").
                    if sp_is_isolated:
                        if "dvc.yaml:" in k:
                            _, bare = k.split("dvc.yaml:", 1)
                            raw_status[f"{sp}/dvc.yaml:{bare}"] = v
                        else:
                            raw_status[f"{sp}/dvc.yaml:{k}"] = v
                    else:
                        raw_status[k] = v
            # else: keep the wrapper key — sub-project is internally up-to-date
            # but the parent's dvc.lock needs refreshing.
        # DVC status keys have the form:
        #   "dvc.yaml:stage_name"         root pipeline
        #   "sub1/dvc.yaml:stage_name"    subproject pipeline
        # Parse each key into (display_name, bare_stage_name, subproject_path).
        # Using a display_name of "sub1/stage_name" for subproject stages avoids
        # collisions when a subproject stage shares a name with a root stage.
        raw_stale_stages: dict[str, tuple[str, str | None, list]] = {}
        for k, v in raw_status.items():
            # Skip DVC-tracked files (.dvc entries) — they are not pipeline
            # stages. Stages marked ["always changed"] are kept so the user
            # sees them in the pipeline status output.
            if k.endswith(".dvc"):
                continue
            if "dvc.yaml:" in k:
                prefix, bare_name = k.split("dvc.yaml:", 1)
                subproject = prefix.rstrip("/") if prefix else None
            else:
                bare_name = k
                subproject = None
            if subproject:
                display_name = f"{subproject}:{bare_name}"
            elif bare_name in sp_by_stage_name:
                # Wrapper stage kept in place (sub-project internally up-to-
                # date but parent dvc.lock needs refreshing).
                display_name = f"{sp_by_stage_name[bare_name]} (subproject)"
            else:
                display_name = bare_name
            raw_stale_stages[display_name] = (bare_name, subproject, v)
        root_stages_config = ck_info.get("pipeline", {}).get("stages", {})
        # Lazily load subproject ck_info for configured_outputs lookup
        sp_stages_config: dict[str, dict] = {}
        ck_infos: dict[str | None, dict] = {None: ck_info}
        for subproject in ck_info.get("subprojects", []):
            if not isinstance(subproject, dict) or not subproject.get("path"):
                continue
            sp = Path(subproject["path"]).as_posix()
            try:
                sp_ck = calkit.load_calkit_info(wdir=sp)
                ck_infos[sp] = sp_ck
                sp_stages_config[sp] = sp_ck.get("pipeline", {}).get(
                    "stages", {}
                )
            except Exception:
                pass
        # Build stage ordering from root dvc.yaml; subproject stages sort after.
        dvc_yaml_stages: list[str] = []
        dvc_yaml_stage_defs: dict[str, dict] = {}
        if os.path.isfile("dvc.yaml"):
            try:
                with open("dvc.yaml") as f:
                    dvc_yaml = calkit.ryaml.load(f)
                dvc_yaml_stage_defs = (dvc_yaml or {}).get("stages", {})
                dvc_yaml_stages = list(dvc_yaml_stage_defs.keys())
            except Exception:
                pass
        ordered_stale_stages = {}
        dvc_yaml_stage_order = {
            name: i for i, name in enumerate(dvc_yaml_stages)
        }

        def _stage_sort_key(display_name: str) -> tuple[int, int]:
            # Subproject stages always sort after root stages (bucket 1 vs 0).
            bare, sp, _ = raw_stale_stages[display_name]
            if sp is None:
                base = bare.split("@")[0]
                return (
                    0,
                    dvc_yaml_stage_order.get(base, len(dvc_yaml_stages)),
                )
            return (1, 0)

        for display_name in sorted(
            raw_stale_stages.keys(), key=_stage_sort_key
        ):
            bare_name, subproject, status_data = raw_stale_stages[display_name]
            # Frozen stages are intentionally pinned: never report them as
            # stale (and they are never reproduced). Iterated stages have a
            # "name@param" bare name, so look up config by the base name too.
            base_name = get_calkit_stage_name(bare_name)
            if subproject is None:
                frozen_cfg = root_stages_config.get(
                    bare_name, root_stages_config.get(base_name, {})
                )
            else:
                sp_cfg = sp_stages_config.get(subproject, {})
                frozen_cfg = sp_cfg.get(bare_name, sp_cfg.get(base_name, {}))
            if isinstance(frozen_cfg, dict) and _coerce_bool(
                frozen_cfg.get("frozen", False)
            ):
                continue
            if subproject is None:
                stage_cfg = root_stages_config.get(bare_name, {})
                # One finding paths has outputs calkit.yaml doesn't give too
                if bare_name in dvc_stage_outs and (
                    not stage_cfg or get_list_files(stage_cfg, "outputs")
                ):
                    stage_cfg = stage_cfg | {
                        "outputs": dvc_stage_outs[bare_name]
                    }
            else:
                stage_cfg = sp_stages_config.get(subproject, {}).get(
                    bare_name, {}
                )
            # DVC reports subproject stage paths relative to the repo root
            # (e.g., "sub1/out.txt"), but calkit.yaml stores them relative to
            # the subproject dir ("out.txt"). Prefix with the subproject path
            # so configured_outputs matches DVC's reported paths.
            raw_outputs = [
                output.get("path", str(output))
                if isinstance(output, dict)
                else str(output)
                for output in stage_cfg.get("outputs", [])
                if not is_list_file(output)
            ]
            if subproject:
                # Use posix separators so these match DVC's reported paths
                # (which are always forward-slash, repo-root-relative). Using
                # the OS-native separator here would, on Windows, produce a
                # backslash variant that escapes path dedup and shows up as a
                # duplicate stale output alongside DVC's posix path.
                configured_outputs = [
                    (Path(subproject) / p).as_posix() for p in raw_outputs
                ]
            else:
                configured_outputs = raw_outputs
            # For isolated subprojects, DVC reports paths relative to the
            # subproject dir; prefix them so all paths are parent-relative.
            # A stage is subproject-originating if it carries a subproject
            # path ("{sp}:{stage}") or is a kept wrapper for a subproject
            # ("{sp} (subproject)", whose bare name is a known subproject).
            is_subproject = (
                subproject is not None or bare_name in sp_by_stage_name
            )
            ordered_stale_stages[display_name] = StaleStage.from_status_data(
                status_data=status_data,
                configured_outputs=configured_outputs,
                path_prefix=subproject
                if subproject in isolated_sp_paths
                else None,
                is_subproject=is_subproject,
                declared_always_run=_coerce_bool(stage_cfg.get("always_run"))
                if isinstance(stage_cfg, dict)
                else False,
            )
        # Stages generated for a stage, e.g., detecting its inputs, show as
        # the stage
        ordered_stale_stages = fold_generated_stale_stages(
            ordered_stale_stages, ck_infos
        )
        for display_name in ordered_stale_stages:
            if display_name not in raw_stale_stages:
                sp_name, sep, bare = display_name.rpartition(":")
                raw_stale_stages[display_name] = (
                    bare,
                    sp_name if sep else None,
                    [],
                )
        if targets:
            ordered_stale_stages = {
                display_name: stale_stage
                for display_name, stale_stage in ordered_stale_stages.items()
                if any(
                    _status_target_matches(
                        target,
                        display_name,
                        raw_stale_stages[display_name][0],
                        raw_stale_stages[display_name][1],
                        stale_stage,
                    )
                    for target in targets
                )
            }
        # Git-ignored files inside directory inputs. DVC hashes a directory
        # input as a whole without consulting .gitignore, so a stray ignored
        # file (scratch data, an editor backup) changes the hash yet shows up
        # in neither Git status nor DVC's file-level status. The stage then
        # looks stale for no visible reason, and since Git doesn't carry the
        # file to other machines, a fresh checkout such as CI hashes the
        # directory differently and the stage flips between stale and
        # up-to-date depending on where it's run (calkit#1036). Scan the
        # compiled dvc.yaml deps rather than calkit.yaml inputs: stage kinds
        # add deps of their own (a notebook's include_paths, say) and dvc.yaml
        # is exactly what DVC hashes. Only directories are inspected, so file
        # deps like cleaned notebooks or environment lock files are never
        # considered. Files DVC tracks (e.g., an upstream stage's outputs) are
        # ignored by Git on purpose and are excluded, as is anything matched
        # by .dvcignore, which DVC skips when hashing.
        stale_by_base: dict[str, list[StaleStage]] = {}
        for display_name, stale_stage in ordered_stale_stages.items():
            bare_name, subproject, _ = raw_stale_stages[display_name]
            # Only root stages are scanned; iterated stages are keyed
            # "name@param" in DVC status, so match on the base name
            if subproject is None:
                stale_by_base.setdefault(
                    get_calkit_stage_name(bare_name), []
                ).append(stale_stage)
        ignored_files_in_inputs: dict[str, dict[str, list[str]]] = {}
        # Directories are shared between stages, so list each one only once.
        # The Git repo and DVC index are only resolved once a directory
        # actually needs listing, so a pipeline without directory inputs
        # never pays for them.
        ignored_files_by_dir: dict[str, list[str]] = {}
        stage_dirs: list[tuple[str, str]] = []
        for name, stage_def in dvc_yaml_stage_defs.items():
            if not isinstance(stage_def, dict):
                continue
            for dep in stage_def.get("deps", []) or []:
                if not isinstance(dep, str):
                    continue
                # Deps are relative to the stage's wdir, if it has one
                dep_path = Path(
                    os.path.normpath(
                        os.path.join(stage_def.get("wdir", ""), dep)
                    )
                ).as_posix()
                if not os.path.isdir(dep_path):
                    continue
                # Calkit writes these when compiling, on every machine, e.g.,
                # the folder a document's components are copied into
                local_dir = calkit.core.LOCAL_DIR
                if calkit.latex.COMPONENTS_DIR in dep_path.split("/") or (
                    f"{dep_path}/".startswith(f"{local_dir}/")
                ):
                    continue
                if targets and not any(
                    target in {name, f"dvc.yaml:{name}"}
                    or _paths_overlap(Path(target).as_posix(), dep_path)
                    for target in targets
                ):
                    continue
                stage_dirs.append((name, dep_path))
        if stage_dirs:
            dirs = list(dict.fromkeys(d for _, d in stage_dirs))
            ignored_files_by_dir = {d: [] for d in dirs}
            git_repo = calkit.git.get_repo()
            git_root = str(git_repo.working_tree_dir)
            # One listing for every directory, chunked to stay under
            # command line length limits, rather than a subprocess each
            listing = ""
            for i in range(0, len(dirs), 100):
                # Git prints paths relative to the repo root, which may be
                # above the project, so make them project-relative; -z
                # keeps unusual file names from being quoted
                listing += git_repo.git.ls_files(
                    "-z",
                    "--others",
                    "--ignored",
                    "--exclude-standard",
                    "--",
                    *[os.path.abspath(d) for d in dirs[i : i + 100]],
                )
                listing += "\0"
            for ignored_path in dict.fromkeys(listing.split("\0")):
                if not ignored_path:
                    continue
                ignored_path = Path(
                    os.path.relpath(os.path.join(git_root, ignored_path))
                ).as_posix()
                if any(
                    ignored_path == out or ignored_path.startswith(out + "/")
                    for out in dvc_out_paths
                ):
                    continue
                if dvc_repo is not None and dvc_repo.dvcignore.is_ignored_file(
                    os.path.abspath(ignored_path)
                ):
                    continue
                for d in dirs:
                    if ignored_path.startswith(d + "/") or d == ".":
                        ignored_files_by_dir[d].append(ignored_path)
        for name, dep_path in stage_dirs:
            files = ignored_files_by_dir[dep_path]
            if not files:
                continue
            # When DVC reports the directory (or, if the dep was expanded
            # around a subproject, a path inside it) as modified, annotate
            # that input on the stale stage; otherwise it goes in the
            # status-wide list as something that will bite elsewhere
            annotated = False
            for stale_stage in stale_by_base.get(
                get_calkit_stage_name(name), []
            ):
                for modified_input in stale_stage.modified_inputs:
                    inside = [
                        p
                        for p in files
                        if p == modified_input
                        or p.startswith(modified_input.rstrip("/") + "/")
                    ]
                    if inside:
                        stale_stage.ignored_files_in_inputs[modified_input] = (
                            inside
                        )
                        annotated = True
            if not annotated:
                ignored_files_in_inputs.setdefault(name, {})[dep_path] = files
        gated_stages = result.get("gated_stages", {})
        for display_name, stale_stage in ordered_stale_stages.items():
            reason = gated_stages.get(
                display_name, gated_stages.get(display_name.split("@")[0])
            )
            if reason is not None:
                stale_stage.cannot_run_here = reason
        result["stale_stages"] = ordered_stale_stages
        return PipelineStatus(
            has_pipeline=result["has_pipeline"],
            environment_checks=result["environment_checks"],
            environment_states=result.get("environment_states", {}),
            cleaned_notebooks=result["cleaned_notebooks"],
            stale_stages=result["stale_stages"],
            errors=result["errors"],
            ignored_files_in_inputs=ignored_files_in_inputs,
            switches=result.get("switches", {}),
            gated_stages=result.get("gated_stages", {}),
            dvc_data_status=dvc_data_status,
            storage_problems=storage_problems,
        )
    finally:
        if wdir is not None:
            os.chdir(prev_cwd)


def get_map_paths_outputs(stage: dict) -> list[str]:
    """Where a ``map-paths`` stage writes, relative to the project, which it
    declares under ``paths`` rather than ``outputs``.
    """
    from calkit.models.pipeline import MapPathsStage

    if stage.get("kind") != "map-paths":
        return []
    try:
        parsed = MapPathsStage.model_validate(stage)
    except Exception:
        return []
    return [
        posixpath.normpath(posixpath.join(parsed.wdir or "", mapping.out_path))
        for mapping in parsed.paths
    ]


def get_cell_output_paths(
    stage: dict, ck_info: dict | None = None
) -> list[str]:
    """Where a notebook stage saves what its cells are marked to make,
    relative to the project, which it declares under ``cell_outputs``
    rather than ``outputs``: its values file, and each figure and table.
    The project's parameters, in ``ck_info``, name the values file of a
    stage whose parameters use them.
    """
    from calkit.notebooks import get_stage_values_path

    if stage.get("kind") != "jupyter-notebook":
        return []
    marks = [o for o in stage.get("cell_outputs") or [] if isinstance(o, dict)]
    paths = []
    if any(o.get("kind") == "value" for o in marks) and isinstance(
        stage.get("notebook_path"), str
    ):
        paths.append(get_stage_values_path(stage, ck_info))
    paths += [
        posixpath.normpath(
            posixpath.join(stage.get("wdir") or "", str(o["output_path"]))
        )
        for o in marks
        if o.get("kind") in ("figure", "table") and o.get("output_path")
    ]
    return paths


def get_figure_paths_with_origins(ck_info: dict) -> list[str]:
    """Images calkit.yaml says the origin of, wherever they are: those a
    stage makes, and those recorded under ``misc`` as imported or created
    by someone, e.g., a figure exported into a paper's folder. Documents,
    e.g., a paper's own PDF, aren't figures, nor are copies a ``map-paths``
    stage makes, or the files a stage's iterations write, which only its
    runs name.
    """
    import calkit.detect

    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    documents = {
        str(entry.get("path"))
        for section in ("publications", "presentations")
        for entry in ck_info.get(section) or []
        if isinstance(entry, dict)
    }
    copies = [
        out
        for stage in stages.values()
        if isinstance(stage, dict)
        for out in get_map_paths_outputs(stage)
    ]
    candidates: list[object] = []
    for stage in stages.values():
        if not isinstance(stage, dict) or stage.get("kind") == "latex":
            continue
        for out in stage.get("outputs") or []:
            candidates.append(
                out.get("path") if isinstance(out, dict) else out
            )
        candidates += get_cell_output_paths(stage, ck_info)
    candidates += [
        entry.get("path")
        for entry in ck_info.get("misc") or []
        if isinstance(entry, dict)
        and (entry.get("created_by") or entry.get("imported_from"))
    ]
    paths: list[str] = []
    for path in candidates:
        if not isinstance(path, str) or "{" in path:
            continue
        path = posixpath.normpath(path)
        if (
            posixpath.splitext(path)[1].lower()
            in calkit.detect.FIGURE_EXTENSIONS
            and not any(part.startswith(".") for part in path.split("/"))
            and path not in documents
            and not any(
                path == copy or path.startswith(copy + "/") for copy in copies
            )
            and path not in paths
        ):
            paths.append(path)
    return paths


def get_map_paths_source(stage: dict, path: str) -> str | None:
    """Where a ``map-paths`` stage copied ``path`` from, both relative to the
    project, so a copy can be followed back to whatever made the original.
    """
    from calkit.models.pipeline import MapPathsStage

    if stage.get("kind") != "map-paths":
        return None
    try:
        parsed = MapPathsStage.model_validate(stage)
    except Exception:
        return None
    wdir = parsed.wdir or ""
    target = posixpath.normpath(path)
    for mapping in parsed.paths:
        src = posixpath.normpath(posixpath.join(wdir, mapping.src))
        out = posixpath.normpath(posixpath.join(wdir, mapping.out_path))
        if target == out:
            return src
        # A directory copy maps everything inside it
        if mapping.kind.startswith("dir-") and target.startswith(out + "/"):
            return posixpath.join(src, target[len(out) + 1 :])
    return None


def get_lock_stage_for_output(
    path: str, dvc_lock: dict, valid_stages: set[str] | None = None
) -> str | None:
    """The stage in ``dvc.lock`` that produces ``path``: one that outputs it,
    or else a folder it's in.

    ``valid_stages`` limits matching to stages in the current pipeline, since
    dvc.lock keeps entries that no longer are, e.g., a bare name left from
    before a stage became a matrix, or expansions from an older matrix,
    which have no status. Those are still used as a last resort, since
    naming the stage that most likely produced a file beats naming none.
    """
    # Whether each is an exact match and a current stage
    matches: list[tuple[bool, bool, str]] = []
    for stage_name, stage in (dvc_lock.get("stages") or {}).items():
        is_valid = valid_stages is None or stage_name in valid_stages
        for out in (stage or {}).get("outs") or []:
            out_path = out.get("path") if isinstance(out, dict) else None
            if not out_path:
                continue
            if out_path == path:
                if is_valid:
                    return str(stage_name)
                matches.append((True, False, stage_name))
            elif path.startswith(out_path.rstrip("/") + "/"):
                matches.append((False, is_valid, stage_name))
    if not matches:
        return None
    matches.sort(key=lambda m: (not m[0], not m[1]))
    return matches[0][2]


def get_expansion_names(base: str, yaml_stage: dict) -> set[str] | None:
    """The ``base@...`` stage names DVC generates for a matrix/foreach stage.

    Mirrors DVC's naming: each matrix combination is named by joining its
    values with ``-``; a scalar value contributes ``str(value)`` while a
    list/dict value contributes ``{key}{index}`` (so a ``{_arg0: [..dicts..]}``
    matrix yields ``base@_arg00``, ``base@_arg01``, ...). Returns None when the
    expansion can't be determined statically (e.g. ``foreach: ${var}``).
    """
    matrix = yaml_stage.get("matrix")
    if isinstance(matrix, dict):
        keys = list(matrix.keys())
        value_lists = []
        for k in keys:
            v = matrix[k]
            if not isinstance(v, list):
                return None
            value_lists.append(v)
        names: set[str] = set()
        for combo in itertools.product(
            *(range(len(vl)) for vl in value_lists)
        ):
            comps = []
            for j, k in enumerate(keys):
                val = value_lists[j][combo[j]]
                if isinstance(val, (dict, list)):
                    comps.append(f"{k}{combo[j]}")
                else:
                    comps.append(str(val))
            names.add(f"{base}@{'-'.join(comps)}")
        return names
    foreach = yaml_stage.get("foreach")
    if isinstance(foreach, list):
        return {
            f"{base}@{v if not isinstance(v, (dict, list)) else i}"
            for i, v in enumerate(foreach)
        }
    if isinstance(foreach, dict):
        return {f"{base}@{k}" for k in foreach}
    return None


def get_current_expansions(
    yaml_stages: dict, lock_stages: dict
) -> dict[str, set[str]]:
    """Map each matrix/foreach base to the set of ``@`` stage names the current
    pipeline produces.

    Lets the staleness check drop leftover ``base@...`` lock entries -- old
    matrix combinations (or an older naming scheme) whose objects were later
    gc'd, which would otherwise be wrongly flagged stale. Only bases whose
    computed names actually appear in the lock are returned, so a naming
    mismatch (e.g. a DVC version change) never causes us to hide a real stage.
    """
    lock_names = set(lock_stages)
    result: dict[str, set[str]] = {}
    for base, st in yaml_stages.items():
        if not isinstance(st, dict) or base.startswith("_"):
            continue
        if "matrix" not in st and "foreach" not in st:
            continue
        names = get_expansion_names(base, st)
        if names and (names & lock_names):
            result[base] = names
    return result


def get_stage_inputs_and_outputs(
    dvc_yaml: dict, dvc_lock: dict
) -> dict[str, tuple[list[str], list[str]]]:
    """Each stage's inputs and outputs, relative to the project, with a
    file for any of its parts.

    Stages are read from ``dvc.lock`` where they've run, and from
    ``dvc.yaml`` where they haven't, except for matrix stages, whose
    expansions aren't known until they run.
    """

    def stage_paths(items: list | None, wdir: str) -> list[str]:
        out = []
        for item in items or []:
            if isinstance(item, dict):
                item = item.get("path") or next(iter(item), None)
            if isinstance(item, str) and "${" not in item:
                path = posixpath.normpath(posixpath.join(wdir, item))
                path = calkit.file_parts.to_source(path)
                if path not in out:
                    out.append(path)
        return out

    yaml_stages = dvc_yaml.get("stages") or {}
    lock_stages = dvc_lock.get("stages") or {}
    stages: dict[str, tuple[list[str], list[str]]] = {}
    for name, stage in lock_stages.items():
        base = (yaml_stages.get(name.split("@")[0]) or {}).get("wdir") or ""
        stages[name] = (
            stage_paths((stage or {}).get("deps"), base),
            stage_paths((stage or {}).get("outs"), base),
        )
    for name, stage in yaml_stages.items():
        if (
            not isinstance(stage, dict)
            or name in stages
            or "matrix" in stage
            or "foreach" in stage
        ):
            continue
        wdir = stage.get("wdir") or ""
        stages[name] = (
            stage_paths(stage.get("deps"), wdir),
            stage_paths(stage.get("outs"), wdir),
        )
    return stages


def get_live_lock_stages(lock_stages: dict, yaml_stages: dict) -> dict:
    """The lock entries that are stages of the current pipeline.

    dvc.lock accumulates entries that no longer correspond to anything
    runnable: stages renamed or removed from dvc.yaml, a bare ``name`` left
    from before that stage became a matrix, and expansions of matrix
    combinations that have since changed. dvc/calkit status ignore all of
    them, so the hub and the provenance a local checkout gives do too.
    """
    current_expansions = get_current_expansions(yaml_stages, lock_stages)
    live: dict = {}
    for stage_name, lock_stage in lock_stages.items():
        base = stage_name.split("@")[0]
        if base.startswith("_"):
            continue
        yaml_stage = yaml_stages.get(base)
        if yaml_stage is None:
            continue
        if (
            isinstance(yaml_stage, dict)
            and ("matrix" in yaml_stage or "foreach" in yaml_stage)
            and "@" not in stage_name
        ):
            continue
        if (
            base in current_expansions
            and stage_name not in current_expansions[base]
        ):
            continue
        live[stage_name] = lock_stage
    return live


def find_document_stages(
    path: str,
    kinds: Collection[str] = ("latex", "quarto", "jupyter-notebook"),
    inside: bool = False,
) -> tuple[str | None, dict, list[tuple[str, Stage]]]:
    """Find the project a document is in and the stages that build it.

    A stage builds a document if it's the stage's source, e.g., a latex
    stage's ``target_path``, under its ``wdir``, or for a latex or typst
    stage, the PDF it writes. With ``inside``, ``path`` is a folder, and a stage builds
    it if its source is in it. Paths are compared as real paths, so ``path``
    can be relative to anywhere in the project, and the project is the
    nearest folder at or above it with a ``calkit.yaml``.

    Returns the project folder, or ``None`` outside one, its info, and each
    stage's name and model, in the order they're defined.
    """
    from calkit.models.pipeline import JupyterNotebookStage, QuartoStage

    models: dict[str, tuple[type[Stage], str]] = {
        "latex": (LatexStage, "target_path"),
        "quarto": (QuartoStage, "target_path"),
        "jupyter-notebook": (JupyterNotebookStage, "notebook_path"),
        "typst": (TypstStage, "target_path"),
    }
    real_path = os.path.realpath(path)
    target = os.path.normcase(real_path)
    project_dir = real_path if inside else os.path.dirname(real_path)
    while not os.path.isfile(os.path.join(project_dir, "calkit.yaml")):
        parent = os.path.dirname(project_dir)
        if parent == project_dir:
            return None, {}, []
        project_dir = parent
    ck_info = calkit.load_calkit_info(wdir=project_dir, read_only=True)
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    found: list[tuple[str, Stage]] = []
    for name, stage in stages.items() if isinstance(stages, dict) else []:
        kind = stage.get("kind") if isinstance(stage, dict) else None
        if kind not in kinds or kind not in models:
            continue
        model, field = models[kind]
        try:
            s = model.model_validate(stage | {"name": name})
        except ValueError:
            continue
        paths = [getattr(s, field)]
        if isinstance(s, LatexStage) and not inside:
            paths.append(s.pdf_path)
        elif isinstance(s, TypstStage) and not inside:
            paths.append(s.resolved_output_path)
        for p in paths:
            built = os.path.normcase(
                os.path.realpath(os.path.join(project_dir, s.wdir or "", p))
            )
            if built == target or (
                inside and built.startswith(target.rstrip(os.sep) + os.sep)
            ):
                found.append((name, s))
                break
    return project_dir, ck_info, found


def get_stage_for_output(path: str, ck_info: dict) -> str | None:
    """Return the name of the pipeline stage that produces ``path``, if any.

    A stage produces everything inside a directory it declares as an output
    or writes into through ``map-paths``, and an iterated stage produces
    what its output templates match, e.g., ``results/{case}.csv``. A stage
    declaring the path itself wins, then one whose template matches it,
    then the one declaring the innermost directory that contains it.
    """
    target = posixpath.normpath(Path(path).as_posix())
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    if not isinstance(stages, dict):
        return None
    templated: str | None = None
    containing: tuple[int, str] | None = None
    for name, stage in stages.items():
        if not isinstance(stage, dict):
            continue
        wdir = stage.get("wdir") or ""
        declared = [
            out.get("path") if isinstance(out, dict) else out
            for out in stage.get("outputs") or []
        ]
        outs = [
            posixpath.normpath(posixpath.join(wdir, Path(p).as_posix()))
            for p in declared
            if p and isinstance(p, str)
        ]
        outs += get_map_paths_outputs(stage) + get_cell_output_paths(
            stage, ck_info
        )
        for out in outs:
            if target == out:
                return str(name)
            if (
                templated is None
                and stage.get("iterate_over")
                and "{" in out
                and compile_output_template(out).match(target)
            ):
                templated = str(name)
            # Except the project root, which would claim every path
            if (
                out != "."
                and target.startswith(out + "/")
                and (containing is None or len(out) > containing[0])
            ):
                containing = (len(out), str(name))
    if templated is not None:
        return templated
    return containing[1] if containing else None


# What a stage can be named in calkit.yaml
STAGE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


class OutputTakenError(ValueError):
    """An output another stage already makes."""


def get_stage_to_add(
    stage: dict,
    ck_info: dict,
    name: str | None = None,
    is_tracked: Callable[[str], bool] = lambda path: False,
) -> tuple[str, dict]:
    """The name and stage to add to the pipeline for ``stage``, as written
    in calkit.yaml, checked against the models.

    A taken name gets a number appended; without one, it's named after its
    first output. An output another stage already makes is refused, and
    one already in Git, as ``is_tracked`` says, stays there.
    """
    from calkit.models.pipeline import Pipeline

    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    stage = dict(stage)
    outputs = []
    for out in stage.get("outputs") or []:
        raw_path = out["path"] if isinstance(out, dict) else str(out)
        path = posixpath.normpath(raw_path.replace("\\", "/"))
        if posixpath.isabs(path) or path == ".." or path.startswith("../"):
            raise ValueError(f"Invalid output path: {raw_path!r}")
        producer = get_stage_for_output(path, ck_info)
        if producer is not None:
            raise OutputTakenError(f"'{path}' is made by stage '{producer}'")
        # One in Git stays there, whether given as a path or a mapping,
        # e.g., a slide's, unless it says where it's stored
        if not isinstance(out, dict):
            out = (
                {"path": path, "storage": "git"} if is_tracked(path) else path
            )
        elif "storage" not in out and is_tracked(path):
            out = out | {"path": path, "storage": "git"}
        outputs.append(out)
    if outputs:
        stage["outputs"] = outputs
    first = outputs[0] if outputs else None
    first_path = first["path"] if isinstance(first, dict) else first
    stem = posixpath.splitext(posixpath.basename(first_path or ""))[0]
    base_name = name or (
        re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-") or "figure"
        if first_path
        else "stage"
    )
    if not STAGE_NAME_RE.fullmatch(base_name or ""):
        raise ValueError(f"Invalid stage name: {name!r}")
    stage_name = base_name
    n = 2
    while stage_name in stages:
        stage_name = f"{base_name}-{n}"
        n += 1
    # Validated as a one-stage pipeline, for the dispatch on kind
    try:
        Pipeline.model_validate({"stages": {stage_name: stage}})
    except Exception as e:
        raise ValueError(f"Invalid stage: {e}")
    return stage_name, stage


def write_stage_from_script(
    plan: dict, ck_info: dict, wdir: str = "."
) -> list[str]:
    """Write what ``get_stage_from_script_plan`` planned, as ``calkit xr``
    would: the stage and any new environment into ``ck_info``, which is
    left to the caller to write, and the environment's spec and the
    documents changed to show the output, returning their paths, which
    include the copy those documents showed before if it's deleted.
    """
    from calkit.models.pipeline import Pipeline

    stage_name = plan["stage_name"]
    # Validated as a one-stage pipeline, for the dispatch on kind
    try:
        Pipeline.model_validate({"stages": {stage_name: plan["stage"]}})
    except Exception as e:
        raise ValueError(f"Invalid stage: {e}")
    texts = dict(plan["included"])
    if plan["environment_spec_path"] and (
        plan["environment_spec_content"] is not None
    ):
        texts[plan["environment_spec_path"]] = plan["environment_spec_content"]
    # Nothing is written through a symlink that leads out of the project
    root = os.path.realpath(wdir)
    for path in texts:
        real = os.path.realpath(os.path.join(wdir, path))
        if not real.startswith(root + os.sep):
            raise ValueError(f"'{path}' leads outside the project")
    for path, text in texts.items():
        full = os.path.join(wdir, path)
        os.makedirs(os.path.dirname(full) or wdir, exist_ok=True)
        # Keeping the file's line endings, whatever this system's are
        newline = "\n"
        if os.path.isfile(full):
            with open(full, "rb") as f:
                newline = "\r\n" if b"\r\n" in f.read() else "\n"
        with open(full, "w", encoding="utf-8", newline=newline) as f:
            f.write(text)
    # Nothing shows the copy the documents showed before, so it goes, and
    # syncing deletes it from Overleaf too
    replaced = plan.get("replaced")
    if replaced:
        replaced_path = os.path.realpath(os.path.join(wdir, replaced))
        if replaced_path.startswith(root + os.sep) and os.path.isfile(
            replaced_path
        ):
            os.remove(replaced_path)
            texts[replaced] = ""
    if plan["environment_is_new"]:
        ck_info.setdefault("environments", {})[plan["environment"]] = plan[
            "env"
        ]
    pipeline = ck_info.setdefault("pipeline", {})
    stages = pipeline.get("stages") or {}
    stages[stage_name] = plan["stage"]
    pipeline["stages"] = stages
    return list(texts)


def get_output_storage_map(
    ck_info: dict | None = None,
    wdir: str | None = None,
) -> dict[str, str]:
    """Get a map of pipeline output paths to their explicitly-set storage.

    Only outputs with an explicitly-set ``storage`` key in ``calkit.yaml``
    are included so that default-DVC outputs still go through auto-detection.

    Parameters
    ----------
    ck_info : dict | None
        Calkit project info dict. Loaded from ``calkit.yaml`` if not provided.
    wdir : str | None
        Working directory. Defaults to the current working directory.

    Returns
    -------
    dict[str, str]
        Mapping of posix file path to storage type, e.g.
        ``{"figures/plot.png": "git", "data/archive": "dvc-zip"}``.
        Plain string outputs (no explicit ``storage`` key) are not included.
    """
    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir)
    pipeline = ck_info.get("pipeline", {})
    if not pipeline:
        return {}
    stages = pipeline.get("stages", {})
    result: dict[str, str] = {}
    for stage in stages.values():
        if not isinstance(stage, dict):
            continue
        # Output paths are relative to the stage's working directory
        wdir = stage.get("wdir") or "."
        for out in stage.get("outputs", []):
            if isinstance(out, dict) and "path" in out and "storage" in out:
                path = Path(os.path.normpath(os.path.join(wdir, out["path"])))
                result[path.as_posix()] = out["storage"]
        for out in stage.get("cell_outputs") or []:
            if out.get("output_path") and out.get("storage"):
                path = Path(
                    os.path.normpath(os.path.join(wdir, out["output_path"]))
                )
                result[path.as_posix()] = out["storage"]
    return result


def _dump_yaml_if_changed(data, fpath: str, verbose: bool = False) -> bool:
    """Write ``data`` to ``fpath`` as YAML only if it changes the file.

    ``calkit status`` recompiles the pipeline to DVC on every call, and the VS
    Code extension polls status continuously. Blindly rewriting an identical
    file causes two problems: (1) bumping ``dvc.yaml``'s mtime wakes the
    extension's file watcher, which triggers yet another status poll---an
    endless loop that keeps re-taking DVC's lock; and (2) the serializer formats
    slightly differently across platforms and ruamel versions, so the file
    churns in Git for no real change. Comparison is on the parsed structure, so
    trivial reformatting is not treated as a change. DVC keys stage staleness on
    ``dvc.lock`` (not on ``dvc.yaml``'s mtime), so skipping a no-op write is
    safe. Returns whether the file was written.

    A file that exists is replaced all at once, so nothing reading it, e.g.,
    a run's DVC while an editor checks status with a version of Calkit that
    compiles the pipeline differently, finds it empty or half written. What
    replaces it is written in the ``.calkit/local`` beside it, which Git
    ignores, and is on the same drive, as moving it into place needs.
    """
    if os.path.isfile(fpath):
        try:
            with open(fpath) as f:
                if (calkit.ryaml.load(f) or {}) == data:
                    return False
        except Exception:
            # Unreadable or invalid existing YAML: fall through and overwrite.
            pass
    if verbose:
        typer.echo(f"Writing to {os.path.basename(fpath)}")
    newline = calkit.git.get_checkout_newline(fpath)
    # Through a symlink, the file it leads to is what's replaced
    real_fpath = os.path.realpath(fpath)
    # One that can't be written to isn't replaced either
    if os.path.isfile(real_fpath) and os.access(real_fpath, os.W_OK):
        tmp_fpath = None
        try:
            fd, tmp_fpath = tempfile.mkstemp(
                dir=calkit.ensure_local_dir(
                    os.path.dirname(os.path.abspath(fpath))
                ),
                prefix=os.path.basename(real_fpath) + ".",
                suffix=".tmp",
            )
            with os.fdopen(fd, "w", newline=newline) as f:
                calkit.ryaml.dump(data, f)
            shutil.copymode(real_fpath, tmp_fpath)
            # Windows refuses to replace a file while another process reads it
            n_retries = 40 if sys.platform == "win32" else 0
            for n_retries_left in range(n_retries, -1, -1):
                try:
                    os.replace(tmp_fpath, real_fpath)
                    return True
                except PermissionError:
                    if n_retries_left == 0:
                        raise
                    time.sleep(0.05)
        except OSError:
            # Written in place instead, e.g., in a project that can't be
            # added to
            pass
        finally:
            if tmp_fpath is not None:
                with contextlib.suppress(OSError):
                    os.remove(tmp_fpath)
    with open(fpath, "w", newline=newline) as f:
        calkit.ryaml.dump(data, f)
    return True


def _parse_latexmkrc_var(text: str, var: str) -> str | None:
    """Extract a literal ``$<var> = '...'`` assignment from latexmkrc text.

    Returns the assigned string for a simple literal assignment (single- or
    double-quoted), or ``None`` if absent or computed. Anything non-literal
    is intentionally left for the user rather than guessed at.
    """
    match = re.search(
        r"^\s*\$" + re.escape(var) + r"""\s*=\s*['"]([^'"]*)['"]""",
        text,
        flags=re.MULTILINE,
    )
    if match is None:
        return None
    return match.group(1)


def _warn_on_latexmkrc_out_dir_mismatch(
    stage: LatexStage, wdir: str | None = None
) -> None:
    """Warn at compile time if latexmkrc ``$out_dir`` disagrees with the
    stage's ``output_dir``.

    The tracked PDF output path is derived from ``output_dir``, so a latexmkrc
    that redirects the PDF without a matching ``output_dir`` would leave the
    real PDF untracked. Because ``calkit latex build`` runs latexmk with
    ``-cd``, the latexmkrc's ``$out_dir`` is relative to the LaTeX source
    directory, whereas ``output_dir`` (like all Calkit path fields) is relative
    to the stage's working directory; we resolve the former into that same
    frame before comparing. We only read the file when a latexmkrc is
    referenced (rare), so there is no cost on the common path.
    """
    if stage.latexmkrc_path is None:
        return
    # Stage path fields are relative to the stage's wdir, which in turn is
    # relative to the (sub)project being compiled.
    base = os.path.join(wdir or ".", stage.wdir) if stage.wdir else wdir or "."
    try:
        with open(os.path.join(base, stage.latexmkrc_path)) as f:
            text = f.read()
    except OSError:
        return
    rc_out_dir = _parse_latexmkrc_var(text, "out_dir")
    if rc_out_dir is None:
        # Absent or computed (non-literal): nothing reliable to compare.
        return
    source_dir = os.path.dirname(stage.target_path)
    # Resolve the source-relative $out_dir into the stage's path frame (the
    # same frame as output_dir). An empty or "." $out_dir means "next to the
    # source", which is what output_dir=None also means. Comparison uses native
    # os.path; the resolved value is converted to POSIX only for display.
    rc_resolved = os.path.normpath(os.path.join(source_dir or ".", rc_out_dir))
    next_to_source = os.path.normpath(source_dir or ".")
    if stage.output_dir is None:
        declared = next_to_source
    else:
        declared = os.path.normpath(stage.output_dir)
    if rc_resolved == declared:
        return
    rc_posix = Path(rc_resolved).as_posix()
    if rc_resolved == next_to_source:
        fix = "remove output_dir (the PDF is written next to the source)"
    else:
        fix = f"set output_dir: {rc_posix}"
    warnings.warn(
        f"LaTeX stage '{stage.name}': latexmkrc '{stage.latexmkrc_path}' "
        f"sets $out_dir={rc_out_dir!r} (relative to the source, i.e. "
        f"{rc_posix!r} in the stage's path frame), but the stage's output_dir "
        f"is {stage.output_dir!r}. The tracked PDF output path is derived from "
        "output_dir, so these should agree or the compiled PDF may not be "
        f"tracked. {fix}.",
        stacklevel=2,
    )


def _ensure_calkit_gitattributes(wdir: str | None = None) -> bool:
    """Pin the line endings of Calkit's own generated files to LF.

    Several of them are committed *and* hashed by DVC as stage
    dependencies -- an environment's lock file most of all. Git rewrites
    text files to CRLF on checkout when ``core.autocrlf`` is on, which is
    the default for Git for Windows, and DVC hashes the working tree, so a
    Windows collaborator's checkout disagrees with everyone else's
    ``dvc.lock`` and the stage reads stale forever. Writing the file with
    LF is not enough: the rewrite happens on the way out of Git, after we
    are done.

    DVC recommends the same mechanism for cross-platform work, but applied
    to everything (``* text=auto eol=lf``, plus ``core.autocrlf false``);
    see its guide to running on Windows. This rule is deliberately
    narrower, since normalizing a project's own files is the project's
    call and doing it unasked would renormalize files nobody meant to
    touch. The two agree in direction, so a project that follows DVC's
    advice as well loses nothing.

    ``.gitattributes`` outranks ``core.autocrlf``, so this holds however
    the user has Git configured.

    Scoped to ``.calkit`` --- everything Calkit generates, and nothing a
    project writes for itself. Deliberately not narrower than that: the
    files here that are both committed and hashed are spread across
    ``env-locks`` and ``envs``, in ``.json``, ``.yml`` and ``.txt``, and
    an allowlist of those would silently stop covering the next one
    added. Ignored files inside ``.calkit`` pick up the rule too, which
    costs nothing, since Git never rewrites what it isn't tracking.

    Locks a project keeps outside ``.calkit`` --- ``uv.lock``,
    ``pixi.lock``, a ``.python-version`` beside an environment spec ---
    are not covered. They are written by their own tools, and normalizing
    a project's own files is the project's call; DVC's guide to running on
    Windows covers them.
    """
    return _write_managed_gitignore_block(
        os.path.join(wdir, ".gitattributes") if wdir else ".gitattributes",
        marker="calkit generated files",
        lines=["/.calkit/** text eol=lf"],
    )


def _ensure_latex_aux_gitignore(
    stage: LatexStage, wdir: str | None = None
) -> bool:
    """Ensure a managed ``.gitignore`` block ignores LaTeX aux files.

    The block lives in the LaTeX source directory's ``.gitignore`` rather than
    inside the build/output directory, which may not exist at compile time and
    can be wiped by a clean build (``latexmk -C``). The globs are unanchored,
    so aux files are caught wherever latexmk writes them relative to the
    source -- next to it, or in an ``aux``/output subdirectory via
    ``$aux_dir``/``$out_dir``/``output_dir``. A stage's own ``aux_dir`` is
    also ignored whole, from its own ``.gitignore`` if it's outside the
    source directory. ``*.pdf`` is never ignored so the compiled output
    stays tracked.

    Returns True if ``.gitignore`` was modified.
    """

    def norm(path: str) -> str:
        return posixpath.normpath(path.replace("\\", "/"))

    aux_globs = [
        # Acronym lists from glossaries
        "*.acn",
        "*.acr",
        "*.alg",
        "*.aux",
        "*.bbl",
        "*.bcf",
        "*.blg",
        # Back references from backref
        "*.brf",
        "*.dvi",
        # Endnotes from endnotes
        "*.ent",
        "*.fdb_latexmk",
        "*.fls",
        "*.glg",
        "*.glo",
        "*.gls",
        "*.idx",
        "*.ilg",
        "*.ind",
        "*.ist",
        # Lists of algorithms and listings
        "*.loa",
        "*.lof",
        "*.log",
        "*.lol",
        "*.lot",
        "*.nav",
        # Nomenclature from nomencl
        "*.nlg",
        "*.nlo",
        "*.nls",
        "*.out",
        "*.run.xml",
        "*.snm",
        # Written by elsarticle, among other classes
        "*.spl",
        "*.synctex.gz",
        # The list of todos from todonotes
        "*.tdo",
        # Theorem lists from ntheorem
        "*.thm",
        "*.toc",
        "*.vrb",
        "*.xdv",
    ]
    # Written by Calkit before the pipeline runs or is checked, and when
    # syncing with Overleaf, for a document that loads it
    if stage._loads_calkit:
        aux_globs.append("/calkit.sty")
    # Stage path fields are relative to the stage's wdir, which in turn is
    # relative to the (sub)project being compiled.
    base = os.path.join(wdir or ".", stage.wdir) if stage.wdir else wdir or "."
    source_dir = os.path.dirname(stage.target_path)
    gitignore_path = os.path.join(base, source_dir, ".gitignore")
    # An aux dir is ignored whole, since packages like glossaries write
    # files with extensions no list could anticipate. Pure path
    # arithmetic, since os.path.relpath resolves 'aux' to a device on
    # Windows.
    aux_dir_changed = False
    if stage.aux_dir is not None:
        aux = norm(stage.aux_dir)
        src = norm(source_dir or ".")
        # Unless the PDF goes there too
        pdf_there = (
            stage.output_dir is not None and norm(stage.output_dir) == aux
        )
        if (
            aux in (".", "..")
            or aux.startswith(("../", "/"))
            or re.match(r"[A-Za-z]:", aux)
        ):
            # The project itself, or outside it
            pass
        elif src == "." or aux.startswith(src + "/"):
            rel = aux if src == "." else aux[len(src) + 1 :]
            aux_globs.append(f"/{rel}/*")
            if pdf_there:
                aux_globs.append(f"!/{rel}/*.pdf")
        elif not (src + "/").startswith(aux + "/"):
            # The source's .gitignore can't name it, so it ignores itself
            aux_dir_changed = _write_managed_gitignore_block(
                os.path.join(base, aux, ".gitignore"),
                marker="calkit latex aux files",
                lines=["*"] + (["!*.pdf"] if pdf_there else []),
            )
    source_changed = _write_managed_gitignore_block(
        gitignore_path, marker="calkit latex aux files", lines=aux_globs
    )
    return source_changed or aux_dir_changed


def sync_markdown(
    ck_info: dict | None = None, wdir: str | None = None
) -> "calkit.markdown.MarkdownExpansion":
    """Extract what the project's Markdown files declare, and persist envs.

    Run as preprocessing, before environments are checked, because an
    environment declared in Markdown has to be in ``calkit.yaml`` before
    anything tries to create or enter it.
    """
    import calkit.markdown

    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir)
    markdown = calkit.markdown.expand_ck_info(ck_info, wdir=wdir)
    if markdown.environments:
        _write_markdown_environments(markdown, wdir=wdir)
    return markdown


def _write_markdown_environments(
    markdown: "calkit.markdown.MarkdownExpansion", wdir: str | None = None
) -> bool:
    """Persist Markdown-declared environments into ``calkit.yaml``.

    A stage's command runs ``calkit xenv -n <env>`` as a subprocess, which
    reads environments back off disk, so an environment that lives only in
    memory can't be entered. Writing it here keeps every existing
    environment code path working unchanged.

    The Markdown stays authoritative: these entries are rewritten from it
    on every compile, and each carries a ``description`` saying so.

    Returns True if ``calkit.yaml`` was modified.
    """
    import calkit.markdown

    ck_yaml_path = os.path.join(wdir, "calkit.yaml") if wdir else "calkit.yaml"
    if not os.path.isfile(ck_yaml_path):
        return False
    with open(ck_yaml_path) as f:
        data = calkit.ryaml.load(f) or {}
    created_envs_key = (
        "environments" not in data or data["environments"] is None
    )
    if created_envs_key:
        data["environments"] = {}
    envs = data["environments"]
    changed = False
    for env_name, env in markdown.environments.items():
        if envs.get(env_name) == env:
            continue
        envs[env_name] = env
        changed = True
    # An environment a file declared on an earlier compile and no longer
    # does---renamed, or removed---would otherwise stay behind for good.
    # The generated description is what marks an entry as one of these,
    # so a user's own environments are never touched.
    for env_name in list(envs):
        if env_name in markdown.environments:
            continue
        source = calkit.markdown.env_source_path(envs[env_name])
        if source is not None and source in markdown.markdown_paths:
            del envs[env_name]
            changed = True
    if changed:
        # Separate a newly created 'environments' section from what comes
        # before it, the way the rest of the file is written
        if created_envs_key and hasattr(
            data, "yaml_set_comment_before_after_key"
        ):
            try:
                data.yaml_set_comment_before_after_key(
                    "environments", before="\n"
                )
            except Exception:
                pass
        _dump_yaml_if_changed(data, ck_yaml_path)
    return changed


def _write_managed_gitignore_block(
    gitignore_path: str, marker: str, lines: list[str]
) -> bool:
    """Create or update a marker-delimited block in a ``.gitignore`` file, or
    one written like it, e.g., ``.dvcignore``.

    The block is replaced in place if it already exists (so it stays free of
    duplicate/stale entries across recompiles) and appended otherwise, unless
    it would be empty.
    Returns True if the file was modified.
    """
    begin = f"# >>> {marker} (managed by calkit) >>>"
    end = f"# <<< {marker} <<<"
    block = "\n".join([begin] + lines + [end])
    existing = ""
    if os.path.isfile(gitignore_path):
        with open(gitignore_path) as f:
            existing = f.read()
    block_re = re.compile(
        re.escape(begin) + r".*?" + re.escape(end), flags=re.DOTALL
    )
    if block_re.search(existing):
        updated = block_re.sub(lambda _: block, existing)
        if updated == existing:
            return False
        with open(gitignore_path, "w") as f:
            f.write(updated)
        return True
    # Nothing to add
    if not lines:
        return False
    parent = os.path.dirname(gitignore_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    separator = (
        "" if not existing else ("\n" if existing.endswith("\n") else "\n\n")
    )
    with open(gitignore_path, "a") as f:
        f.write(separator + block + "\n")
    return True


def _revision_key(
    wdir: str | None, paths: list[str]
) -> Callable[[str], str] | None:
    """Return something that names a Git revision by what ``paths`` hold.

    Stages whose inputs are revisions rather than files put the key in
    their command, so DVC can see when either revision's content changes.
    Content rather than commits, since a merge, a rebase, or a commit to
    anything else makes a new commit without changing what's read. None
    when there's no repo to ask, in which case those stages fall back to
    running every time.
    """
    import hashlib

    try:
        repo = calkit.git.get_repo(wdir)
    except Exception:
        return None
    # Git paths are relative to the repo root, not the stage's directory
    prefix = os.path.relpath(
        os.path.realpath(wdir or "."), os.path.realpath(repo.working_dir)
    )
    pathspecs = []
    for path in paths:
        path = path.rstrip("/")
        if prefix != "." and not prefix.startswith(".."):
            path = f"{Path(prefix).as_posix()}/{path}"
        # A DVC-tracked input's content is named by its pointer
        pathspecs += [path, f"{path}.dvc"]

    def key(ref: str) -> str:
        sha = calkit.git.resolve_ref(repo, ref)
        if sha is None:
            # A revision that isn't there at all compiles as written; the
            # command reports it properly when the stage runs
            return "missing"
        try:
            listing = str(repo.git.ls_tree("-r", sha, "--", *pathspecs))
        except Exception:
            return sha[:12]
        # A .gitignore beside the inputs doesn't change what's read
        entries = [
            line
            for line in listing.splitlines()
            if Path(line.split("\t", 1)[-1]).name != ".gitignore"
        ]
        return hashlib.sha256("\n".join(entries).encode()).hexdigest()[:12]

    return key


def _stage_revision_key(
    wdir: str | None, stage: Stage
) -> Callable[[str], str] | None:
    """A revision key over what this stage reads."""
    paths = [calkit.file_parts.to_source(p) for p in stage.dvc_deps]
    paths = [p for p in paths if not p.startswith(".calkit/")]
    return _revision_key(wdir, paths)


# Stage kinds whose code imports packages, so on _system gets whatever this
# machine has installed, with the command to make an environment for it.
# MATLAB is an app, so _system is how it's usually run.
SYSTEM_ENV_RISKY_KINDS = {
    "python-script": ("a Python script", "calkit new uv-env"),
    "r-script": ("an R script", "calkit new renv"),
    "julia-script": ("a Julia script", "calkit new julia-env"),
    "julia-command": ("Julia", "calkit new julia-env"),
}


def _warn_on_system_env(stage_name: str, stage) -> None:
    """Warn that a stage runs code that imports packages with ``_system``,
    which uses whatever this machine has installed.
    """
    from calkit.cli import warn

    if stage.environment != "_system":
        return
    if stage.kind == "jupyter-notebook":
        language = getattr(stage, "language", None) or "python"
        if language == "matlab":
            return
        what = "a notebook"
        new_cmd = (
            "calkit new julia-env"
            if language == "julia"
            else "calkit new uv-env"
        )
    elif stage.kind in SYSTEM_ENV_RISKY_KINDS:
        what, new_cmd = SYSTEM_ENV_RISKY_KINDS[stage.kind]
    else:
        return
    warn(
        f"Stage '{stage_name}' runs {what} with the '_system' environment, "
        "so it uses whatever version and packages each machine has "
        "installed, and may fail or give different results elsewhere. "
        f"Create an environment for it, e.g., with '{new_cmd}', and set the "
        "stage's environment to it.",
        err=True,
    )


# Where a stage's detected inputs are written, by its name
DETECTED_INPUTS_DIR = calkit.core.DETECTED_INPUTS_DIR
# What the stage detecting a stage's inputs is named after it
DETECT_INPUTS_SUFFIX = "/detect-inputs"
# How a file listing a stage's inputs or outputs is read, by extension
LIST_FILE_EXTENSIONS = (".json", ".yaml", ".yml", ".txt")
# The kind a file named by 'detect_inputs' is detected as, by its extension
DETECT_FROM_KINDS = {
    ".ipynb": "jupyter-notebook",
    ".jl": "julia-script",
    ".m": "matlab-script",
    ".py": "python-script",
    ".r": "r-script",
    ".sh": "shell-script",
}


def get_item_stage_name(stage_name: str, item_name: str) -> str:
    """Return the name of the stage an iterated stage's item compiles to
    when its stage finds paths, e.g., ``fit[a]`` for ``fit@a``, since DVC
    keeps '@' for the items of its own iterated stages.
    """
    return f"{stage_name}[{item_name}]"


def parse_generated_stage_name(name: str) -> tuple[str, str | None] | None:
    """Return the stage a stage compiling made was made for, with its item,
    or None for the one detecting its inputs, or None if it isn't one.

    A prefix, e.g., a subproject's ``sub:``, is kept on the stage's name.
    """
    prefix, sep, bare = name.rpartition(":")
    # An item of DVC's own iterated stages, whatever its value ends with
    if "@" in bare:
        return None
    if bare.endswith(DETECT_INPUTS_SUFFIX) and bare != DETECT_INPUTS_SUFFIX:
        return prefix + sep + bare.removesuffix(DETECT_INPUTS_SUFFIX), None
    # Stage names have no '[', and items can have one
    start = bare.find("[")
    if start > 0 and bare.endswith("]") and start < len(bare) - 2:
        return prefix + sep + bare[:start], bare[start + 1 : -1]
    return None


def get_shown_stage_name(name: str) -> str:
    """Return the name a DVC stage is shown as: ``S@item`` for the stage an
    item compiled to, ``S`` for the one detecting S's inputs, and any
    other's own name.
    """
    parsed = parse_generated_stage_name(name)
    if parsed is None:
        return name
    stage_name, item_name = parsed
    return stage_name if item_name is None else f"{stage_name}@{item_name}"


def get_calkit_stage_name(name: str) -> str:
    """Return the name in ``calkit.yaml`` of the stage a DVC stage is
    compiled from, e.g., ``fit`` for ``fit@a``, ``fit[a]``, or
    ``fit/detect-inputs``.
    """
    return get_shown_stage_name(name).split("@")[0]


def find_dvc_stage_names(name: str, dvc_names: Iterable[str]) -> list[str]:
    """Return those of DVC's stages a name is for: its own, or if there's
    none, the ones its items compiled to, e.g., ``fit[a]`` and ``fit[b]``
    for ``fit``, or ``fit[a]`` for ``fit@a``.
    """
    dvc_names = list(dvc_names)
    if name in dvc_names:
        return [name]
    return [
        dvc_name
        for dvc_name in dvc_names
        if (parsed := parse_generated_stage_name(dvc_name)) is not None
        and parsed[1] is not None
        and name in (parsed[0], get_shown_stage_name(dvc_name))
    ]


def fold_generated_stale_stages(
    stale_stages: dict[str, "StaleStage"],
    ck_infos: dict[str | None, dict],
    wdir: str | None = None,
) -> dict[str, "StaleStage"]:
    """Return stale stages as they're shown, with an item's own stage as
    the item, and the one detecting a stage's inputs folded into it, or
    into those of its items that read what changed.

    ``stale_stages`` is keyed as ``get_status`` shows them, i.e., with a
    subproject's prefixed like ``sub:stage``, and ``ck_infos`` holds each
    project's info by its subproject path, None for this one.
    """
    import json

    def get_shown_names(display_name: str) -> list[str] | None:
        # The stages or items a generated stage's state belongs to
        parsed = parse_generated_stage_name(display_name)
        if parsed is None or display_name.endswith(" (subproject)"):
            return None
        shown_name, item_name = parsed
        if item_name is not None:
            return [f"{shown_name}@{item_name}"]
        prefix, sep, stage_name = shown_name.rpartition(":")
        subproject = prefix if sep else None
        info = ck_infos.get(subproject) or {}
        stage = ((info.get("pipeline") or {}).get("stages") or {}).get(
            stage_name
        )
        if not isinstance(stage, dict) or not stage.get("iterate_over"):
            return [shown_name]
        # Detection covers every item, so only those reading a modified
        # input, or one that was missing, are stale, or all of them if none
        # does, e.g., its command changed
        modified = set(stale_stages[display_name].modified_inputs)
        stage_wdir = stage.get("wdir") or "."
        items = get_iteration_items(stage, params=info.get("parameters"))
        units = get_detect_units(
            stage_name, stage, params=info.get("parameters")
        )
        hit = []
        for item_name, json_path in zip(items, units, strict=True):
            path = os.path.join(
                wdir or ".", subproject or ".", stage_wdir, json_path
            )
            try:
                with open(path, encoding="utf-8") as f:
                    detected = dict(json.load(f))
            except (OSError, ValueError, TypeError):
                detected = {}
            in_project, missing = (
                {
                    posixpath.normpath(
                        posixpath.join(subproject or ".", stage_wdir, p)
                    )
                    for p in detected.get(field) or []
                    if isinstance(p, str)
                }
                for field in ("inputs", "missing")
            )
            if modified & in_project or any(
                os.path.exists(os.path.join(wdir or ".", p)) for p in missing
            ):
                hit.append(item_name)
        return [f"{shown_name}@{n}" for n in (hit or list(items))]

    path_fields = (
        "modified_inputs",
        "modified_outputs",
        "stale_outputs",
        "unmet_requirements",
    )

    def drop_detected(paths: list[str]) -> list[str]:
        return [p for p in paths if f"/{DETECTED_INPUTS_DIR}/" not in f"/{p}"]

    # An item's own stage is the item, and the one detecting inputs adds
    # to the stages or items it's for, without the files it writes
    folded: dict[str, StaleStage] = {}
    detected: list[tuple[list[str], StaleStage]] = []
    for display_name, stale_stage in stale_stages.items():
        shown_names = get_shown_names(display_name)
        if shown_names is None:
            folded[display_name] = stale_stage
        elif "@" in get_shown_stage_name(display_name):
            folded[shown_names[0]] = stale_stage.model_copy(
                update={
                    f: drop_detected(getattr(stale_stage, f))
                    for f in path_fields
                }
            )
        else:
            detected.append((shown_names, stale_stage))
    for shown_names, stale_stage in detected:
        for shown_name in shown_names:
            target = folded.setdefault(shown_name, StaleStage())
            for field in path_fields:
                values = getattr(target, field)
                values += [
                    p
                    for p in drop_detected(getattr(stale_stage, field))
                    if p not in values
                ]
            for path, files in stale_stage.ignored_files_in_inputs.items():
                target.ignored_files_in_inputs.setdefault(path, files)
            target.is_subproject = target.is_subproject or (
                stale_stage.is_subproject
            )
            target.cannot_run_here = (
                target.cannot_run_here or stale_stage.cannot_run_here
            )
    return folded


def get_detected_inputs_path(stage_name: str) -> str:
    """Return where a stage's detected inputs are written."""
    return posixpath.join(DETECTED_INPUTS_DIR, stage_name + ".json")


def get_detect_from_paths(stage: dict) -> list[str]:
    """Return the files a stage's inputs are detected from in place of what
    it runs, if any.
    """
    detect_from = stage.get("detect_inputs")
    return (
        [str(p) for p in detect_from] if isinstance(detect_from, list) else []
    )


def is_list_file(entry: Any) -> bool:
    """Whether one of a stage's inputs or outputs is a file listing more."""
    return isinstance(entry, dict) and entry.get("kind") == "list-file"


def get_list_files(stage: dict, field: str) -> list[dict]:
    """Return the files listing more of a stage's ``inputs`` or
    ``outputs``.
    """
    return [e for e in stage.get(field) or [] if is_list_file(e)]


def is_file_part(entry: Any) -> bool:
    """Whether one of a stage's inputs is part of a file, not all of it."""
    return isinstance(entry, dict) and entry.get("kind") in (
        "file-part",
        "python-object",
        "fragment",
        "markdown-include",
    )


def get_own_paths(stage: dict, field: str) -> list[str]:
    """Return the paths among a stage's ``inputs`` or ``outputs``, apart
    from the files listing more.
    """
    paths = []
    for entry in stage.get(field) or []:
        path = entry if isinstance(entry, str) else (entry or {}).get("path")
        if isinstance(path, str) and not is_list_file(entry):
            paths.append(path)
    return paths


def stage_finds_paths(stage: Any) -> bool:
    """Whether a stage's inputs or outputs include what it finds for itself:
    inputs it detects, paths listed in files, or for an iterated one, the
    outputs of another stage's item named by its values.
    """
    return isinstance(stage, dict) and bool(
        stage.get("detect_inputs")
        or get_list_files(stage, "inputs")
        or get_list_files(stage, "outputs")
        or (
            stage.get("iterate_over")
            and any(
                isinstance(entry, dict)
                and "{" in str(entry.get("from_stage_outputs") or "")
                for entry in stage.get("inputs") or []
            )
        )
    )


def read_listed_paths(path: str, wdir: str | None = None) -> list | None:
    """Return the inputs or outputs a file lists, written as they would be
    in the stage, or None if it isn't there.

    A ``.txt`` file has a path per line, and any other a list.
    """
    ext = posixpath.splitext(path)[1].lower()
    if ext not in LIST_FILE_EXTENSIONS:
        raise ValueError(
            f"Can't read the paths '{path}' lists, since its extension isn't "
            f"one of {', '.join(LIST_FILE_EXTENSIONS)}"
        )
    try:
        with open(os.path.join(wdir or ".", path), encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    listed: Any
    try:
        if ext == ".txt":
            listed = [ln.strip() for ln in text.splitlines() if ln.strip()]
        else:
            listed = calkit.ryaml.load(text)
    except Exception as e:
        raise ValueError(f"Failed to read the paths '{path}' lists: {e}")
    if listed is None:
        return []
    if not isinstance(listed, list) or not all(
        isinstance(entry, str)
        or (isinstance(entry, dict) and isinstance(entry.get("path"), str))
        for entry in listed
    ):
        raise ValueError(
            f"'{path}' must hold a list of paths, each written as it would "
            "be in a stage"
        )
    return [e if isinstance(e, str) else dict(e) for e in listed]


def get_detect_units(
    stage_name: str, stage: dict, params: dict | None = None
) -> dict[str, dict]:
    """Return what detecting a stage's inputs covers, by the file they're
    written to: the stage, or each of an iterated stage's items, with its
    values filled in, in the items' order.
    """
    import hashlib

    if not stage.get("iterate_over"):
        return {get_detected_inputs_path(stage_name): stage}
    body = {k: v for k, v in stage.items() if k != "iterate_over"}
    items = get_iteration_items(stage, params=params)
    folded_names = [name.casefold() for name in items]
    units = {}
    for name, values in items.items():
        # Names differing only by case are one file on some machines
        file_name = name
        if folded_names.count(name.casefold()) > 1:
            digest = hashlib.sha256(name.encode()).hexdigest()[:8]
            file_name = f"{name}-{digest}"
        json_path = get_detected_inputs_path(f"{stage_name}/{file_name}")
        units[json_path] = fill_item_values(body, values)
    return units


def made_by_stage(path: str, made: set[str]) -> bool:
    """Whether a stage makes a path, or something in it, e.g., a folder
    stages write files to, given the paths a project's stages make.
    """
    path = path.rstrip("/")
    for made_path in made:
        made_path = made_path.rstrip("/")
        if (
            path == made_path
            or path.startswith(made_path + "/")
            or made_path.startswith(path + "/")
        ):
            return True
    return False


def path_not_pulled(path: str, wdir: str | None = None) -> bool:
    """Whether a path is kept with DVC but isn't here, e.g., in a fresh
    clone, as itself or in a folder that is.
    """
    import calkit.dvc.zip

    zipped = calkit.dvc.zip.get_zip_path_map(wdir=wdir)
    parts = posixpath.normpath(path).split("/")
    for i in range(1, len(parts) + 1):
        tracked = "/".join(parts[:i])
        full = os.path.join(wdir or ".", tracked)
        if not os.path.exists(full) and (
            tracked in zipped or os.path.isfile(full + ".dvc")
        ):
            return True
    return False


def get_made_paths(ck_info: dict, wdir: str | None = None) -> set[str]:
    """Return the paths a project's stages make, relative to it, including
    those listed in files and those its subprojects' make, so one that isn't
    there yet can be told from one that never will be.
    """
    made = set()
    for subproject in ck_info.get("subprojects") or []:
        if not isinstance(subproject, dict) or not subproject.get("path"):
            continue
        sp_dir = os.path.join(wdir or ".", subproject["path"])
        made |= {
            posixpath.normpath(
                posixpath.join(Path(subproject["path"]).as_posix(), path)
            )
            for path in get_made_paths(
                calkit.load_calkit_info(wdir=sp_dir), wdir=sp_dir
            )
        }
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for stage in stages.values() if isinstance(stages, dict) else []:
        if not isinstance(stage, dict):
            continue
        all_values = list(
            get_iteration_items(
                stage, params=ck_info.get("parameters")
            ).values()
        ) or [{}]
        stage_wdir = stage.get("wdir") or "."
        for values in all_values:
            item = fill_item_values(
                {"outputs": stage.get("outputs") or []}, values
            )
            for list_file in get_list_files(item, "outputs"):
                item["outputs"] += (
                    read_listed_paths(
                        posixpath.normpath(
                            posixpath.join(stage_wdir, list_file["path"])
                        ),
                        wdir=wdir,
                    )
                    or []
                )
            for path in get_own_paths(item, "outputs"):
                made.add(posixpath.normpath(posixpath.join(stage_wdir, path)))
    return made


def _matches(regex: re.Pattern[str], text: str) -> bool:
    return regex.fullmatch(text) is not None


def get_other_output_check(wdir: str | None = None) -> Callable[[str], bool]:
    """A function saying whether a stage outside a project's ``calkit.yaml``
    makes a path, relative to the project, i.e., one of another project in
    the same Git repo that's run along with it, or one written by hand in a
    ``dvc.yaml``.
    """
    import calkit.git
    import calkit.markdown

    project_dir = os.path.abspath(wdir or ".")
    checks: list[tuple[str, Callable[[str], bool]]] = []
    dvc_yaml_paths = {os.path.join(project_dir, "dvc.yaml")}
    top_project_dir = project_dir
    try:
        repo = calkit.git.get_repo(project_dir)
        repo_dir = os.path.realpath(str(repo.working_tree_dir))
        listed = repo.git.ls_files(
            "-z", "-co", "--exclude-standard", "--", "dvc.yaml", "**/dvc.yaml"
        )
    except Exception:
        repo_dir = None
        listed = ""
    if repo_dir is not None:
        # Git's paths have any links followed
        project_dir = os.path.realpath(project_dir)
        dvc_yaml_paths = {os.path.join(project_dir, "dvc.yaml")} | {
            os.path.join(repo_dir, p) for p in listed.split("\0") if p
        }
        folder = top_project_dir = project_dir
        while folder != repo_dir and folder != os.path.dirname(folder):
            folder = os.path.dirname(folder)
            if os.path.isfile(os.path.join(folder, "calkit.yaml")):
                top_project_dir = folder
    for other_dir, info in calkit.iter_projects(wdir=top_project_dir):
        other_dir = os.path.realpath(other_dir)
        if other_dir == os.path.realpath(project_dir):
            continue
        made: set[str] = set()
        try:
            info = calkit.markdown.expand_ck_info(info, wdir=other_dir).ck_info
            made = get_made_paths(info, wdir=other_dir)
            is_made, _ = Pipeline.model_validate(
                info.get("pipeline") or {}
            ).get_output_checks()
            checks.append((other_dir, is_made))
        except Exception:
            # Compiling that project says what's wrong with it
            pass
        checks.append((other_dir, made.__contains__))
    for path in sorted(dvc_yaml_paths):
        try:
            with open(path, encoding="utf-8") as f:
                stages = (calkit.ryaml.load(f) or {}).get("stages") or {}
        except Exception:
            continue
        for stage in stages.values() if isinstance(stages, dict) else []:
            if not isinstance(stage, dict):
                continue
            stage = stage.get("do") or stage
            if str(stage.get("desc") or "").startswith(
                "Automatically generated"
            ):
                continue
            patterns = []
            for field in ("outs", "metrics", "plots"):
                for out in stage.get(field) or []:
                    out = next(iter(out)) if isinstance(out, dict) else out
                    if not isinstance(out, str):
                        continue
                    # A value filled in can be anything
                    patterns.append(
                        "[^/]+".join(
                            re.escape(text)
                            for text in re.split(
                                r"\$\{[^}]*\}", posixpath.normpath(out)
                            )
                        )
                    )
            if patterns:
                checks.append(
                    (
                        os.path.normpath(
                            os.path.join(
                                os.path.dirname(path), stage.get("wdir") or ""
                            )
                        ),
                        functools.partial(
                            _matches, re.compile("|".join(patterns))
                        ),
                    )
                )

    def is_output(path: str) -> bool:
        full = os.path.join(project_dir, path)
        for folder, check in checks:
            try:
                rel = os.path.relpath(full, folder)
            except ValueError:
                # On another drive
                continue
            if check(Path(rel).as_posix()):
                return True
        return False

    return is_output


def expand_found_paths(ck_info: dict, wdir: str | None = None) -> dict:
    """Return project info with the paths stages find for themselves filled
    in: inputs they detect, inputs and outputs listed in files, and which
    item's outputs each item of an iterated stage takes.

    Detecting a stage's inputs is a stage of its own that runs first, which
    the stage then depends on, with what it found. An iterated stage that
    finds paths compiles to a stage per item, e.g., ``fit[a]`` for
    ``fit@a``, since a DVC matrix can't give its items different inputs or
    outputs.

    What was found is read from the files it was last written to, which are
    kept in Git, so this needs nothing to run. The input isn't modified.
    """
    import hashlib
    import json
    import shlex
    from copy import deepcopy

    from calkit.environments import get_env, get_env_lock_fpath

    stages = (ck_info.get("pipeline") or {}).get("stages")
    if not isinstance(stages, dict) or not any(
        stage_finds_paths(stage) for stage in stages.values()
    ):
        return ck_info
    out = deepcopy(ck_info)
    out_stages: dict = out["pipeline"]["stages"]
    params = out.get("parameters")
    envs = out.get("environments") or {}
    made = get_made_paths(out, wdir=wdir)

    def is_there(path: str, stage_wdir: str | None) -> bool:
        # A path that's gone is left out, since DVC can't run with a
        # missing input, unless a stage makes it, which may not have run
        # yet, or it's kept with DVC and only needs pulling
        rel = posixpath.normpath(posixpath.join(stage_wdir or ".", path))
        return (
            os.path.exists(os.path.join(wdir or ".", rel))
            or made_by_stage(rel, made)
            or path_not_pulled(rel, wdir=wdir)
        )

    def read_listed(stage: dict, field: str, name: str) -> list:
        listed: list = []
        for list_file in get_list_files(stage, field):
            path = list_file["path"]
            entries = read_listed_paths(
                posixpath.normpath(
                    posixpath.join(stage.get("wdir") or ".", path)
                ),
                wdir=wdir,
            )
            if entries is None and not is_there(path, stage.get("wdir")):
                raise ValueError(
                    f"Stage '{name}' lists paths in '{path}', which doesn't "
                    "exist"
                )
            listed += [e for e in entries or [] if e not in listed]
        return listed

    def read_found(
        json_path: str, stage_wdir: str | None, field: str = "inputs"
    ) -> list[str]:
        try:
            with open(
                os.path.join(wdir or ".", stage_wdir or ".", json_path),
                encoding="utf-8",
            ) as f:
                found = json.load(f).get(field) or []
        except (OSError, ValueError, AttributeError):
            return []
        return [p for p in found if isinstance(p, str)]

    def get_detect_stage(name: str, stage: dict, units: dict) -> dict:
        # Detection reads what it found last time, so a change to any of
        # it, e.g., calling another function, detects again, as does a
        # change to what's run or the paths it runs with, or one it found
        # being gone, or one that was missing being there, which DVC
        # wouldn't run it again for
        stage_wdir = stage.get("wdir")
        for path in get_detect_from_paths(stage):
            if posixpath.splitext(path)[1].lower() not in DETECT_FROM_KINDS:
                raise ValueError(
                    f"Stage '{name}' can't detect its inputs from '{path}', "
                    "since its extension isn't one of "
                    f"{', '.join(DETECT_FROM_KINDS)}"
                )
        found_inputs: list[str] = []
        gone: list[str] = []
        appeared: list[str] = []
        for json_path in units:
            appeared += [
                path
                for path in read_found(json_path, stage_wdir, "missing")
                if is_there(path, stage_wdir)
            ]
            for path in read_found(json_path, stage_wdir):
                if not is_there(path, stage_wdir):
                    gone.append(path)
                elif path not in found_inputs:
                    found_inputs.append(path)
        key_fields = (
            "kind",
            "script_path",
            "notebook_path",
            "command",
            "environment",
            "wdir",
            "detect_inputs",
            "iterate_over",
            "matlab_path",
            "env_add_path",
        )
        key = hashlib.sha256(
            json.dumps(
                {k: stage.get(k) for k in key_fields}
                | ({"gone": sorted(set(gone))} if gone else {})
                | ({"appeared": sorted(set(appeared))} if appeared else {})
            ).encode()
        ).hexdigest()[:12]
        inputs: list[str] = []
        for unit in units.values():
            # Files named are detected from, or else what it runs
            inputs += get_detect_from_paths(unit) or [
                unit.get("script_path") or unit.get("notebook_path")
            ]
            env_name = unit.get("environment")
            env = get_env(env_name, envs) if env_name else None
            if isinstance(env, dict) and env.get("kind") in (
                "matlab",
                "octave",
            ):
                # Relative to the stage's folder, as its paths are
                lock_path = get_env_lock_fpath(env, str(env_name))
                if lock_path:
                    inputs.append(
                        Path(
                            os.path.relpath(str(lock_path), stage_wdir or ".")
                        ).as_posix()
                    )
        # What other stages make isn't waited on, since detection reads
        # code, which it then runs before
        inputs += [
            p
            for p in found_inputs
            if posixpath.splitext(p)[1].lower() in DETECT_FROM_KINDS
            or not made_by_stage(
                posixpath.normpath(posixpath.join(stage_wdir or ".", p)), made
            )
        ]
        inputs = [p for p in dict.fromkeys(inputs) if p]
        detect_stage = {
            "kind": "command",
            "command": (
                f"calkit detect stage-inputs {shlex.quote(name)} --key {key}"
            ),
            "environment": "_system",
            "inputs": inputs,
            "outputs": [{"path": p, "storage": "git"} for p in units],
            "description": f"Detects the inputs of stage '{name}'.",
        }
        if stage_wdir:
            detect_stage["wdir"] = stage_wdir
        if stage.get("frozen"):
            detect_stage["frozen"] = stage["frozen"]
        return detect_stage

    def add_found(stage: dict, name: str, json_path: str | None) -> dict:
        # A stage with its listed paths and detected inputs its own, apart
        # from what it makes, with one written by hand not added again
        stage_wdir = stage.get("wdir")
        outputs = list(stage.get("outputs") or [])
        outputs += [
            e for e in read_listed(stage, "outputs", name) if e not in outputs
        ]
        own_outputs = [
            posixpath.normpath(p)
            for p in get_own_paths({"outputs": outputs}, "outputs")
        ]
        own_inputs = list(stage.get("inputs") or [])
        new_inputs = [f["path"] for f in get_list_files(stage, "inputs")]
        new_inputs += [f["path"] for f in get_list_files(stage, "outputs")]
        for entry in read_listed(stage, "inputs", name):
            if not is_file_part(entry):
                new_inputs.append(
                    entry if isinstance(entry, str) else entry["path"]
                )
            elif entry not in own_inputs:
                own_inputs.append(entry)
        # Saying which part of a file a stage uses holds over detecting that
        # it reads the file, but not over listing all of it
        part_paths = {
            posixpath.normpath(p)
            for p in get_own_paths(
                {"inputs": [e for e in own_inputs if is_file_part(e)]},
                "inputs",
            )
        }
        if json_path is not None:
            new_inputs.append(json_path)
            new_inputs += [
                p
                for p in read_found(json_path, stage_wdir)
                if is_there(p, stage_wdir)
                and posixpath.normpath(p) not in part_paths
                and not any(
                    posixpath.normpath(p) == o
                    or posixpath.normpath(p).startswith(o + "/")
                    for o in own_outputs
                )
            ]
        declared = {
            posixpath.normpath(p)
            for p in get_own_paths(
                {"inputs": [e for e in own_inputs if not is_file_part(e)]},
                "inputs",
            )
        }
        return stage | {
            "inputs": own_inputs
            + [
                p
                for p in dict.fromkeys(new_inputs)
                if posixpath.normpath(p) not in declared
            ],
            "outputs": outputs,
        }

    expanded: dict = {}
    for name, stage in out_stages.items():
        if not stage_finds_paths(stage):
            expanded[name] = stage
            continue
        units = get_detect_units(name, stage, params=params)
        # A frozen stage's aren't detected, so one whose never were has none
        detects = bool(stage.get("detect_inputs")) and not (
            stage.get("frozen")
            and any(
                not os.path.isfile(
                    os.path.join(wdir or ".", stage.get("wdir") or ".", p)
                )
                for p in units
            )
        )
        if detects:
            detect_name = name + DETECT_INPUTS_SUFFIX
            if detect_name in out_stages:
                raise ValueError(
                    f"Stage '{name}' detects its inputs in a stage named "
                    f"'{detect_name}', which already exists; rename it"
                )
            expanded[detect_name] = get_detect_stage(name, stage, units)
        json_paths: list[str | None] = (
            list(units) if detects else [None] * len(units)
        )
        if not stage.get("iterate_over"):
            expanded[name] = add_found(stage, name, json_paths[0])
            continue
        # Each item compiles to a stage of its own
        items = get_iteration_items(stage, params=params)
        for (item_name, values), unit, json_path in zip(
            items.items(), units.values(), json_paths, strict=True
        ):
            if ":" in item_name or "@" in item_name:
                raise ValueError(
                    f"Item '{item_name}' of stage '{name}' can't have a "
                    "stage of its own, since its name has ':' or '@'"
                )
            item_stage_name = get_item_stage_name(name, item_name)
            if item_stage_name in out_stages:
                raise ValueError(
                    f"Item '{item_name}' of stage '{name}' compiles to a "
                    f"stage named '{item_stage_name}', which already exists; "
                    "rename it"
                )
            expanded[item_stage_name] = add_found(unit, name, json_path)
    out["pipeline"]["stages"] = expanded
    return out


def to_dvc(
    ck_info: dict | None = None,
    wdir: str | None = None,
    write: bool = False,
    verbose: bool = False,
    manage_gitignore: bool = True,
    for_run: bool = False,
    preprocess_stages: bool = False,
) -> dict:
    """Compile a Calkit pipeline to a DVC pipeline.

    If a project has subprojects, their dvc.yaml files are compiled (and
    written if write=True) recursively. DVC's root repro auto-discovers all
    dvc.yaml files in the tree, so no synthetic parent stages are needed.

    Returns a dictionary of DVC stages for the `stages` key of a dvc.yaml.
    Returns ``{}`` when the project has no pipeline and no subprojects (e.g.
    a subproject that is a library with no defined pipeline stages).

    ``for_run`` is for compiling where the stages will run, which is the
    only place an env var a stage depends on is recorded as unset, since
    elsewhere, e.g., an editor's process, it may just not be set.

    ``preprocess_stages`` lets stages write files they read that aren't
    kept in the project, which they depend on, for compiling before the
    pipeline is run or checked. Off otherwise, so compiling has no side
    effects for, e.g., the hub committing an edit.
    """
    import calkit.dvc.zip
    import calkit.latex
    import calkit.markdown
    import calkit.questions
    from calkit.cli import warn
    from calkit.environments import (
        COMPOSITE_ENV_SEP,
        SWITCH_KIND,
        get_env,
        get_env_input_env_vars,
        get_env_input_paths,
        get_env_lock_fpath,
        get_guest_envs,
        get_stage_app_env_name,
        get_switch_options,
        resolve_env_var,
        write_switch_env_lock,
    )
    from calkit.models.io import EnvVarInput, ScheduleInput

    def get_guest_names(env_name: str) -> list[str]:
        # Those of the environments a switch picks from too, since a stage
        # depends on every option's
        env = environments.get(env_name)
        if not isinstance(env, dict):
            return []
        names = [
            name for name, _ in get_guest_envs(env_name, env, environments)
        ]
        if env.get("kind") == SWITCH_KIND:
            for option in get_switch_options(env_name, environments):
                option_env = get_env(option, environments) or {}
                names += [
                    name
                    for name, _ in get_guest_envs(
                        option, option_env, environments
                    )
                ]
        return list(dict.fromkeys(names))

    def get_stage_output_paths(source: str, reader: str) -> list[str]:
        """Return the outputs of a stage, or of one item of an iterated
        stage, named like ``stage@item``, including those listed in files.
        """

        reader_wdir = dvc_stages[reader].get("wdir") or "."

        def get_dvc_out_paths(dvc_stage: dict) -> list[str]:
            # An output kept in Git is a dict keyed by its path
            paths = [
                list(out)[0] if isinstance(out, dict) else out
                for out in dvc_stage.get("outs") or []
            ]
            # Each stage's paths are relative to its own folder
            stage_wdir = dvc_stage.get("wdir") or "."
            if posixpath.normpath(stage_wdir) == posixpath.normpath(
                reader_wdir
            ):
                return paths
            return [
                posixpath.relpath(posixpath.join(stage_wdir, p), reader_wdir)
                for p in paths
            ]

        name, _, item_name = source.partition("@")
        # Each item of one finding paths compiled to a stage of its own
        item_stages = {
            parsed[1]: dvc_stage
            for dvc_name, dvc_stage in dvc_stages.items()
            if (parsed := parse_generated_stage_name(dvc_name)) is not None
            and parsed[0] == name
            and parsed[1] is not None
        }
        dvc_stage = dvc_stages.get(name)
        if dvc_stage is None and not item_stages:
            raise ValueError(
                f"Stage '{reader}' takes inputs from the outputs of "
                f"'{name}', which isn't a stage"
            )
        items = list(item_stages) or list(
            get_iteration_items(
                ((ck_info or {}).get("pipeline") or {})
                .get("stages", {})
                .get(name)
                or {},
                params=(ck_info or {}).get("parameters"),
            )
        )
        if item_name and item_name not in items:
            raise ValueError(
                f"Stage '{reader}' takes inputs from the outputs of "
                f"'{source}', but stage '{name}' has no item '{item_name}'"
            )
        if item_stages:
            return list(
                dict.fromkeys(
                    path
                    for this_name, item_stage in item_stages.items()
                    if not item_name or this_name == item_name
                    for path in get_dvc_out_paths(item_stage)
                )
            )
        outs = get_dvc_out_paths(dvc_stage or {})
        matrix = (dvc_stage or {}).get("matrix")
        if not matrix:
            return outs
        # Items are named in the order their values are combined
        replacements = _expand_matrix(matrix)
        if item_name and len(items) != len(replacements):
            raise ValueError(
                f"Stage '{reader}' takes inputs from the outputs of "
                f"'{source}', but more than one item of stage '{name}' "
                "has the same name"
            )
        taken = (
            [
                replacement
                for this_name, replacement in zip(items, replacements)
                if this_name == item_name
            ]
            if item_name
            else replacements
        )
        # Each output for every item, then the next
        paths = []
        for out in outs:
            for replacement in taken:
                path = out
                for var_name, var_val in replacement.items():
                    path = path.replace(f"${{item.{var_name}}}", str(var_val))
                paths.append(path)
        return list(dict.fromkeys(paths))

    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir)
    if "pipeline" not in ck_info and "subprojects" not in ck_info:
        return {}
    # Replace markdown stages with the stages and environments their blocks
    # declare, before anything else reads this, so env locks, scheduler
    # options and iteration need no knowledge of Markdown.
    markdown = calkit.markdown.expand_ck_info(ck_info, wdir=wdir)
    # Then stages finding paths, including those Markdown declares, are
    # ordinary stages to everything after this
    ck_info = expand_found_paths(markdown.ck_info, wdir=wdir)
    # Likewise give questions-to-latex stages the evidence they read
    ck_info = calkit.questions.expand_questions_stages(ck_info)
    # The project model isn't validated on every load, so this rule is
    # enforced where stages are compiled
    from calkit.models.environments import get_requirements_problem

    for env_name, env in (ck_info.get("environments") or {}).items():
        if isinstance(env, dict) and (
            problem := get_requirements_problem(env)
        ):
            raise ValueError(f"Environment '{env_name}': {problem}")
    if write and markdown.environments:
        _write_markdown_environments(markdown, wdir=wdir)
    # Everything Markdown derives is rewritten on every compile, so it
    # stays out of Git: the extracted scripts, and the spec file and
    # virtualenv of any environment the Markdown declares. One managed
    # block covers them all, which avoids a git check-ignore subprocess
    # per path.
    if write and manage_gitignore and markdown.script_paths:
        # Specs and locks are committed---that is how a Calkit project
        # records its environments---and so is the tooling's own bootstrap
        # (renv's activate.R and .Rprofile, which renv expects in version
        # control). What can't be committed is the installed environment
        # itself: it is large and holds absolute paths from the machine
        # that built it. renv ignores its own library via renv/.gitignore;
        # a virtualenv has nothing equivalent, so name it here.
        def _env_dir(path: str) -> str:
            # An environment described by a spec file in the project
            # directory has no directory of its own, and its virtualenv
            # sits beside that file
            return Path(os.path.dirname(path) or ".").as_posix()

        env_dirs = set()
        for env in markdown.environments.values():
            env_dirs.add(_env_dir(env["path"]))
        # An environment the Markdown only references can live under
        # .calkit/envs too---that is where xr puts one it builds from the
        # code's imports---and its virtualenv needs ignoring just the same.
        for env in (ck_info.get("environments") or {}).values():
            if not isinstance(env, dict) or not env.get("path"):
                continue
            env_dir = _env_dir(env["path"])
            if env_dir.startswith(".calkit/envs/"):
                env_dirs.add(env_dir)
        ignore_lines = ["/.calkit/markdown/"] + [
            "/.venv/" if env_dir == "." else f"/{env_dir}/.venv/"
            for env_dir in sorted(env_dirs)
        ]
        _write_managed_gitignore_block(
            os.path.join(wdir or ".", ".gitignore"),
            marker="calkit markdown derived files",
            lines=ignore_lines,
        )
    # Compile subproject pipelines recursively.
    # For isolated subprojects (those with their own .dvc/ directory), DVC
    # won't cross the .dvc/ boundary during --all-pipelines discovery, so we
    # generate a single wrapper stage per isolated subproject in the parent
    # dvc.yaml.  The wrapper's deps/outs capture the I/O boundary so DVC can
    # order execution correctly across subprojects.
    # For inline subprojects (no .dvc/ dir), DVC discovers them automatically
    # via --all-pipelines so no wrapper stage is needed.
    wrapper_stages: dict[str, dict] = {}
    isolated_sp_paths: list[str] = []
    for subproject in ck_info.get("subprojects", []):
        if not isinstance(subproject, dict) or not subproject.get("path"):
            raise ValueError("Subprojects must have a 'path' defined")
        sp = Path(subproject["path"]).as_posix()
        # The path is relative to this project, which may itself be nested
        sp_dir = os.path.join(wdir, sp) if wdir else sp
        if not os.path.isdir(sp_dir):
            raise NotADirectoryError(f"Subproject path '{sp}' does not exist")
        sp_is_isolated = os.path.isdir(os.path.join(sp_dir, ".dvc"))
        # Always compile the subproject's dvc.yaml recursively.
        # Inline subprojects need their dvc.yaml written so DVC discovers them
        # via --all-pipelines; isolated subprojects get a wrapper stage instead.
        sp_dvc_stages = to_dvc(
            wdir=sp_dir,
            write=write,
            verbose=verbose,
            manage_gitignore=manage_gitignore,
            for_run=for_run,
            preprocess_stages=preprocess_stages,
        )
        if not sp_is_isolated:
            continue
        isolated_sp_paths.append(sp)
        if not sp_dvc_stages:
            warnings.warn(
                f"Subproject '{sp}' has no pipeline stages defined; "
                "no wrapper stage will be created.",
                stacklevel=2,
            )
            continue
        sp_stage_name = Path(sp).name
        wrapper = collapse_dvc_stages(
            sp_dvc_stages,
            cmd=SUBPROJECT_WRAPPER_CMD,
            wdir=sp,
            desc=(
                f"Automatically generated wrapper for subproject '{sp}'. "
                "Changes made here will be overwritten."
            ),
        )
        # The subproject's pipeline, a part of its calkit.yaml kept with its
        # own parts, so the wrapper goes stale when its definition changes,
        # but not when, e.g., its description does
        part = calkit.file_parts.get_path(
            calkit.file_parts.CALKIT_YAML, calkit.file_parts.PIPELINE
        )
        if write:
            sp_info = calkit.load_calkit_info(wdir=sp_dir, read_only=True)
            calkit.file_parts.write(part, sp_info.get("pipeline"), wdir=sp_dir)
        if part not in wrapper["deps"]:
            wrapper["deps"] = sorted(wrapper["deps"] + [part])
        wrapper_stages[sp_stage_name] = wrapper
    if "pipeline" not in ck_info:
        if write and wrapper_stages:
            dvc_yaml_fpath = (
                os.path.join(wdir, "dvc.yaml") if wdir else "dvc.yaml"
            )
            existing = {}
            if os.path.isfile(dvc_yaml_fpath):
                with open(dvc_yaml_fpath) as f:
                    existing = calkit.ryaml.load(f) or {}
            existing.setdefault("stages", {}).update(wrapper_stages)
            _dump_yaml_if_changed(existing, dvc_yaml_fpath)
        return wrapper_stages
    # Detect stages with the old ``slurm:`` field from the raw data, since
    # validation renames it to ``scheduler`` and the validated stages no
    # longer say which spelling they were written with.
    raw_stages = ck_info.get("pipeline", {}).get("stages", {})
    _pre_validate_slurm_stages = [
        sname for sname, sdata in raw_stages.items() if "slurm" in sdata
    ]
    try:
        pipeline = Pipeline.model_validate(ck_info["pipeline"])
    except Exception as e:
        raise ValueError(f"Pipeline is not defined properly: {e}")
    # An iterated stage's environment may depend on its items' values, as
    # long as only the runtime does, since a machine or a switch changes
    # the command the items share
    for stage_name, stage in pipeline.stages.items():
        items = get_stage_items(
            stage_name,
            raw_stages.get(stage_name) or {},
            params=ck_info.get("parameters"),
        )
        if list(items) == [stage_name] or "{" not in stage.environment:
            continue
        if stage.outer_environment != stage.inner_environment and (
            "{" in stage.outer_environment
        ):
            raise ValueError(
                f"Stage '{stage_name}' has environment "
                f"'{stage.environment}', whose outer environment depends on "
                "its items' values; only the inner one can"
            )
        for item_name, item in items.items():
            env_name = str(item["environment"]).split(COMPOSITE_ENV_SEP)[-1]
            env = ck_info.get("environments", {}).get(env_name)
            if env is None:
                raise ValueError(
                    f"Stage '{item_name}' has environment '{env_name}', "
                    "which is not defined in environments"
                )
            if env.get("kind") in ("system", "slurm", "pbs", SWITCH_KIND):
                raise ValueError(
                    f"Stage '{item_name}' has environment '{env_name}' of "
                    f"kind '{env.get('kind')}', but an environment that "
                    "depends on an item's values must be a runtime, e.g., "
                    "'uv' or 'conda', not a machine or a switch"
                )
            stage._item_environments.append(env_name)
    conflicts = set(wrapper_stages) & set(pipeline.stages)
    if conflicts:
        raise ValueError(
            f"Subproject wrapper stage name(s) conflict with parent pipeline "
            f"stage name(s): {sorted(conflicts)}. Rename the subproject "
            f"directory or the conflicting stage(s)."
        )
    # Seed parent stages with wrapper stages so the isolated subproject
    # stages appear in dvc.yaml before the parent's own stages.
    dvc_stages: dict = dict(wrapper_stages)
    # Read existing dvc.yaml now so we can clean up stale .gitignore entries
    # when stage outputs are renamed or removed
    if write:
        dvc_yaml_path = os.path.join(wdir, "dvc.yaml") if wdir else "dvc.yaml"
        if os.path.isfile(dvc_yaml_path):
            with open(dvc_yaml_path) as f:
                existing_dvc_yaml = calkit.ryaml.load(f)
        else:
            existing_dvc_yaml = {}
        if existing_dvc_yaml is None:
            existing_dvc_yaml = {}
        existing_dvc_stages = existing_dvc_yaml.get("stages", {})
    else:
        existing_dvc_stages = {}
    # First, gather up any env lock paths we might need for DVC deps.
    # Include both inner and outer environments so SLURM/PBS env locks are
    # picked up when used as the outer env in a composite environment.
    used_envs: set[str] = set()
    for stage in pipeline.stages.values():
        used_envs.update(stage.environment_names)
    env_lock_fpaths: dict[str, list[str]] = {}
    environments = ck_info.get("environments", {})
    # Environments composed into one are part of it, so their locks are
    # inputs to its stages too
    guest_names = {name: get_guest_names(name) for name in sorted(used_envs)}
    for names in guest_names.values():
        used_envs.update(names)
    env_dvcignores: list[str] = []
    for env_name, env in environments.items():
        if env_name not in used_envs:
            continue
        # Files an env is built or set up from are inputs to every stage
        # using it, as its lock file is. Not a Docker env's: those are
        # copied into the image, and their checksums are in its lock.
        if env.get("kind") != "docker":
            for env_input in get_env_input_paths(env, env_name):
                env_lock_fpaths.setdefault(env_name, []).append(
                    Path(env_input).as_posix()
                )
        if env.get("kind") == SWITCH_KIND and write:
            # The same on every machine, so it is written here rather than
            # by an environment check, which only runs where stages do
            write_switch_env_lock(env_name, environments, wdir=wdir)
        lock_fpath = get_env_lock_fpath(
            env=env, env_name=env_name, as_posix=True, for_dvc=True, wdir=wdir
        )
        if lock_fpath is None:
            continue
        # get_env_lock_fpath prefixes wdir for most env types so the returned
        # path is parent-relative (e.g., "sub1/.calkit/env-locks/main").
        # When writing a subproject dvc.yaml, deps must be relative to that
        # file's directory, so strip the wdir prefix if present.
        if wdir:
            try:
                lock_fpath = Path(lock_fpath).relative_to(wdir).as_posix()
            except ValueError:
                pass
        env_lock_fpaths.setdefault(env_name, []).append(lock_fpath)
        # A uv environment's interpreter comes from a .python-version next
        # to its spec, not from the lock, which records only a
        # requires-python floor. Without it as a dependency, changing the
        # pin would leave every stage in this environment looking current.
        if env.get("kind") == "uv":
            spec_dir = os.path.dirname(env.get("path", ""))
            pv_path = Path(
                os.path.join(spec_dir, ".python-version")
            ).as_posix()
            pv_full = os.path.join(wdir, pv_path) if wdir else pv_path
            if os.path.isfile(pv_full):
                env_lock_fpaths[env_name].append(pv_path)
        # An environment that installs the project itself---by pointing at
        # the project's own spec file, or by naming the project root as a
        # path dependency---is a pointer to the working tree, so the lock
        # says nothing about the code it resolves to: the source has to be
        # a dependency in its own right or editing the package would leave
        # its stages looking current.
        language = calkit.markdown.env_local_source_language(env, wdir=wdir)
        if language is not None:
            for source_path in calkit.markdown.local_package_source_paths(
                language, wdir=wdir
            ):
                if source_path not in env_lock_fpaths[env_name]:
                    env_lock_fpaths[env_name].append(source_path)
                # Running a stage writes bytecode here, which would make
                # every stage in the environment stale as soon as it ran
                pattern = f"/{source_path}/**/__pycache__/"
                if language == "python" and pattern not in env_dvcignores:
                    env_dvcignores.append(pattern)
    for host_name, names in guest_names.items():
        for name in names:
            for lock_path in env_lock_fpaths.get(name, []):
                if lock_path not in env_lock_fpaths.setdefault(host_name, []):
                    env_lock_fpaths[host_name].append(lock_path)
    project_params = expand_project_parameters(ck_info.get("parameters", {}))
    # Convert legacy sbatch stages to shell-script + scheduler and rename
    # old `slurm:` stage fields to `scheduler:`, updating calkit.yaml
    # in-place when write=True so the file stays in sync.
    converted_stages = pipeline.convert_sbatch_stages()
    slurm_field_stages = [
        sname
        for sname in _pre_validate_slurm_stages
        if sname not in converted_stages
    ]
    if write and (converted_stages or slurm_field_stages):
        for sname in converted_stages:
            typer.echo(
                f"Converted legacy 'sbatch' stage '{sname}' to 'shell-script' "
                "with 'scheduler' options in calkit.yaml"
            )
        for sname in slurm_field_stages:
            typer.echo(
                f"Renamed 'slurm' field to 'scheduler' in stage '{sname}' "
                "in calkit.yaml"
            )
        ck_yaml_path = (
            os.path.join(wdir, "calkit.yaml") if wdir else "calkit.yaml"
        )
        with open(ck_yaml_path) as _f:
            ck_yaml_data = calkit.ryaml.load(_f) or {}
        for sname, sdata in converted_stages.items():
            ck_yaml_data["pipeline"]["stages"][sname] = sdata
        for sname in slurm_field_stages:
            stage_data = ck_yaml_data["pipeline"]["stages"][sname]
            stage_data["scheduler"] = stage_data.pop("slurm")
        _dump_yaml_if_changed(ck_yaml_data, ck_yaml_path)
    # Validate and initialize scheduler options (SLURM/PBS) for stages
    # whose outer environment is a job scheduler. Env defaults are applied
    # at job-submission time, not here.
    pipeline.set_stage_scheduler_options(environments=environments)
    # Env vars each stage depends on, its own and its environments'
    for stage in pipeline.stages.values():
        names = [i.name for i in stage.inputs if isinstance(i, EnvVarInput)]
        for env_name in stage.environment_names:
            env = environments.get(env_name) or {}
            names += get_env_input_env_vars(env)
            if env.get("kind") == SWITCH_KIND:
                for option in get_switch_options(env_name, environments):
                    names += get_env_input_env_vars(
                        get_env(option, environments) or {}
                    )
            for guest_name in get_guest_names(env_name):
                names += get_env_input_env_vars(environments[guest_name])
        stage._env_var_names = sorted(set(names))
    # Tell procedure stages where their procedure is written down, which
    # only calkit.yaml knows
    pipeline.resolve_procedure_paths(procedures=ck_info.get("procedures", {}))
    # Values quoted from references are written to a file of their own, so
    # a document quoting them depends on it, not on all of calkit.yaml, and
    # it has to be there before stages work out what they depend on
    if write:
        from calkit.references.values import write_values_file

        write_values_file(ck_info, wdir=wdir)
    # Stages that work out what they depend on from the project, which only
    # the pipeline knows the location of
    pipeline.preprocess_stages(wdir, write_files=preprocess_stages)
    # The parts of calkit.yaml each stage reads, which it depends on instead
    # of all of it, once preprocessing has found what each stage reads
    parts_read = pipeline.set_file_parts(ck_info, project_dir=wdir)
    if write:
        # The resolved setup commands each stage runs, written beside the
        # pipeline so the compiled command can name a path instead of
        # carrying shell-quoted text, which no single quoting survives on
        # both cmd.exe and a POSIX shell. Written after the merge above,
        # which is what works out the list.
        setup_files = [
            path
            for stage in pipeline.stages.values()
            if (path := stage.write_setup_file(wdir=wdir)) is not None
        ]
        # Not committed: unlike an import's lock, this is derived from
        # calkit.yaml and rewritten by every compile, which is to say by
        # every 'calkit run' and 'calkit status' -- the same reason a
        # cleaned notebook isn't committed either.
        if manage_gitignore and setup_files:
            _write_managed_gitignore_block(
                os.path.join(wdir, ".gitignore") if wdir else ".gitignore",
                marker="calkit stage setup",
                lines=["/.calkit/stage-setup/"],
            )
        # Committed, unlike the setup files, so a remote workspace gets them
        # with the rest of the snapshot
        command_files = [
            path
            for stage in pipeline.stages.values()
            if isinstance(stage, ShellCommandStage)
            and (path := stage.write_command_file(wdir=wdir)) is not None
        ]
        # Hashes of this machine's values, so like the setup files they are
        # rewritten by every compile and not committed
        env_var_files = [
            path
            for stage in pipeline.stages.values()
            if (
                path := stage.write_env_var_file(
                    {
                        name: resolve_env_var(name, ck_info, wdir=wdir)
                        for name in stage._env_var_names
                    },
                    wdir=wdir,
                    keep_unset=not for_run,
                )
            )
            is not None
        ]
        if manage_gitignore and env_var_files:
            _write_managed_gitignore_block(
                os.path.join(wdir, ".gitignore") if wdir else ".gitignore",
                marker="calkit stage env vars",
                lines=["/.calkit/env-vars/"],
            )
        # The parts stages read, except the values quoted from references,
        # which are written above for documents to read, then any left from
        # stages that no longer read them
        written: set[str] = set()
        from_sources = []
        for part in parts_read:
            parsed = calkit.file_parts.parse_path(part)
            if parsed is None:
                continue
            source, section, part_item = parsed
            if calkit.file_parts.is_from_source(source, section):
                from_sources.append(part)
            elif section == calkit.file_parts.REFERENCE_VALUES:
                continue
            else:
                calkit.file_parts.write(
                    part,
                    calkit.file_parts.get_calkit_yaml_data(
                        ck_info, section, part_item
                    ),
                    wdir=wdir,
                )
            written.add(part)
        calkit.file_parts.write_from_sources(
            from_sources, wdir=wdir, stages=pipeline._part_stages
        )
        calkit.file_parts.remove_unused(written, wdir=wdir)
        # The current period of each schedule a stage runs on, so the stage
        # goes out of date when the next period starts
        for stage in pipeline.stages.values():
            for i in stage.inputs:
                if isinstance(i, ScheduleInput):
                    i.write_period_file(wdir=wdir)
        # The window and last full day of each date-range period, so an item
        # goes out of date daily while its period is open. Only when
        # preprocessing, since these can be committed.
        if preprocess_stages:
            pipeline.write_date_range_state(wdir=wdir)
        # Remove files left by stages that were renamed, deleted, or no
        # longer need one, since the command files are committed
        for gen_dir, kept in [
            ("stage-setup", setup_files),
            ("stage-commands", command_files),
            ("env-vars", env_var_files),
        ]:
            gen_dpath = os.path.join(wdir or ".", ".calkit", gen_dir)
            if not os.path.isdir(gen_dpath):
                continue
            kept_names = {posixpath.basename(p) for p in kept}
            for fname in os.listdir(gen_dpath):
                fpath = os.path.join(gen_dpath, fname)
                if fname not in kept_names and os.path.isfile(fpath):
                    os.remove(fpath)
        # Only when there is a lock file to protect. A project with no
        # environment that locks under .calkit has nothing whose hash a
        # line-ending rewrite could change, and shouldn't get a
        # .gitattributes it never needed.
        if manage_gitignore and (
            command_files
            or any(
                Path(p).as_posix().startswith(".calkit/env-locks/")
                for paths in env_lock_fpaths.values()
                for p in paths
            )
        ):
            _ensure_calkit_gitattributes(wdir=wdir)
    # Ensure environment lock files are set as stage inputs if necessary
    pipeline.ensure_env_lock_paths_are_inputs(env_lock_fpaths=env_lock_fpaths)
    # Now convert Calkit stages into DVC stages
    output_dvcignores: list[str] = []
    output_gitignores: list[str] = []
    warned_on = set()
    for stage_name, stage in pipeline.stages.items():
        # Once for all the stages an iterated one's items compiled to
        ck_stage_name = get_calkit_stage_name(stage_name)
        if stage.environment == "_system" and ck_stage_name not in warned_on:
            warned_on.add(ck_stage_name)
            _warn_on_system_env(ck_stage_name, stage)
        # MATLAB code runs with 'calkit matlab' in a MATLAB environment, or
        # else with the MATLAB found by name, which has no folders of its own
        if isinstance(stage, MatlabStage) and not stage.runs_in_shell:
            # Every one it may run in, i.e., each item's, and what a switch
            # may pick, since they share a command
            env_names = []
            for env_name in stage._item_environments or [
                stage.inner_environment
            ]:
                env = get_env(env_name, environments) or {}
                if env.get("kind") == SWITCH_KIND:
                    env_names += get_switch_options(env_name, environments)
                else:
                    env_names.append(env_name)
            in_matlab_env = {
                (get_env(env_name, environments) or {}).get("kind")
                in ("matlab", "matlab-docker", "octave")
                for env_name in env_names
            }
            if len(in_matlab_env) > 1:
                raise ValueError(
                    f"Stage '{stage_name}' may run in MATLAB environments "
                    "and others, whose commands differ: "
                    + ", ".join(env_names)
                )
            stage._in_matlab_env = in_matlab_env.pop()
            stage._in_matlab_docker_env = any(
                (get_env(env_name, environments) or {}).get("kind")
                == "matlab-docker"
                for env_name in env_names
            )
        # An app that exports runs in the stage's environment, if it's in
        # one, as each item's is when it depends on their values
        if isinstance(stage, AppExportStage):
            item_env = (stage._item_environments or [stage.environment])[0]
            if get_stage_app_env_name(
                {"kind": stage.kind, "environment": item_env}, environments
            ):
                stage._app_env = stage.inner_environment
        if (
            isinstance(stage, MatlabStage)
            and stage.finds_matlab
            and stage.env_add_path != "merge"
        ):
            raise ValueError(
                f"Stage '{stage_name}' sets 'env_add_path', but has no "
                "MATLAB environment"
            )
        # If this stage is a Jupyter notebook stage, we need to update its
        # parameters if any reference project-level parameters
        if stage.kind == "jupyter-notebook":
            stage.update_parameters(params=project_params)
        # The one form of arg that isn't passed as a single argument
        for arg in getattr(stage, "args", None) or []:
            if is_flag_and_value(arg):
                warnings.warn(
                    f"Stage '{stage_name}' has the arg {arg!r}, which the "
                    "shell splits into separate arguments. Write each as "
                    f"its own item instead: {arg.split()}.",
                    stacklevel=2,
                )
        dvc_stage = stage.to_dvc()
        # For formatting an iterated stage's paths for DVC
        format_dict: dict[str, Any] = {}
        # Check if this stage iterates, which means we should create a matrix
        # stage
        if stage.iterate_over is not None:
            # Process a list of iterations into a DVC matrix stage, and
            # format the DVC stage to refer to its items' values
            dvc_matrix, format_dict = get_iteration_matrix(
                stage.iterate_over, params=project_params
            )
            try:
                cmd = dvc_stage["cmd"]
                cmd = cmd.format(**format_dict)
                dvc_stage["cmd"] = cmd
            except Exception as e:
                raise ValueError(
                    (
                        f"Failed to format cmd '{cmd}': "
                        f"{e.__class__.__name__}: {e}"
                    )
                )
            formatted_deps = []
            formatted_outs = []
            for dep in dvc_stage.get("deps", []):
                try:
                    formatted_deps.append(dep.format(**format_dict))
                except Exception as e:
                    raise ValueError(
                        (
                            f"Failed to format dep '{dep}' with "
                            f"'{format_dict}': "
                            f"{e.__class__.__name__}: {e}"
                        )
                    )
            for out in dvc_stage.get("outs", []):
                try:
                    if isinstance(out, dict):
                        formatted_outs.append(
                            {
                                str(list(out.keys())[0]).format(
                                    **format_dict
                                ): dict(list(out.values())[0])
                            }
                        )
                    else:
                        formatted_outs.append(out.format(**format_dict))
                except Exception as e:
                    raise ValueError(
                        (
                            f"Failed to format out '{out}' with "
                            f"'{format_dict}': "
                            f"{e.__class__.__name__}: {e}"
                        )
                    )
            dvc_stage["deps"] = formatted_deps
            dvc_stage["outs"] = formatted_outs
            dvc_stage["matrix"] = dvc_matrix
        # Expand any directory deps that contain isolated subprojects so DVC
        # doesn't try to traverse into their .dvcignore files
        if isolated_sp_paths:
            expanded_deps = []
            for dep in dvc_stage.get("deps", []):
                expanded_deps.extend(
                    _expand_dep_excluding_subprojects(
                        dep, isolated_sp_paths, root=wdir
                    )
                )
            dvc_stage["deps"] = expanded_deps
        # Add a description to the DVC stage
        desc = (
            f"Automatically generated from the '{stage_name}' stage "
            "in calkit.yaml. Changes made here will be overwritten."
        )
        dvc_stage["desc"] = desc
        dvc_stages[stage_name] = dvc_stage
        # A Calkit stage can compile into more than one DVC stage when the
        # work has genuinely different inputs
        # Per stage, since what a revision's key covers depends on what the
        # stage reads. Never cached across calls: a key is bound to one
        # repo, and a process can compile pipelines in several.
        for extra_name, extra_stage in stage.extra_dvc_stages(
            revision_key=_stage_revision_key(wdir, stage)
        ).items():
            # Raised rather than worked around with a suffix: a generated
            # name is addressable (calkit run <name>) and is the stage's
            # identity in dvc.lock, so a name that shifted when the
            # pipeline changed would cause spurious re-runs and orphaned
            # lock entries. Renaming the conflicting stage is a one-word
            # fix; an unpredictable name isn't.
            if extra_name in pipeline.stages or extra_name in dvc_stages:
                raise ValueError(
                    f"Stage '{stage_name}' generates a stage named "
                    f"'{extra_name}', which already exists; rename the "
                    "conflicting stage"
                )
            dvc_stages[extra_name] = extra_stage
        # Check for any outputs that should be ignored/unignored.
        # Skipped when manage_gitignore=False (e.g., status checks) to avoid
        # spawning a git subprocess per output (~100 ms each).
        if write and manage_gitignore:
            repo = calkit.git.get_repo(wdir)
            # A subproject is usually a plain subdirectory rather than its
            # own git repo, so an output path relative to it (``wdir``) must
            # be re-based onto the enclosing repo's root before it's handed
            # to the ignore helpers below, or they'd write the rule into the
            # top-level .gitignore under the wrong, subproject-relative path.
            repo_root = Path(repo.working_dir).resolve()
            wdir_rel = Path(wdir or ".").resolve().relative_to(repo_root)
            wdir_rel_posix = wdir_rel.as_posix()

            def _repo_rel(p: str) -> str:
                return f"{wdir_rel_posix}/{p}" if wdir_rel_posix != "." else p

            # Ensure we catch any Jupyter Notebook outputs
            outputs: list[StageOutput] = list(stage.outputs or [])
            if stage.kind == "jupyter-notebook":
                outputs += stage.notebook_outputs
            elif stage.kind == "marimo-html-wasm":
                outputs += stage.app_outputs
            elif stage.kind == "references-check":
                outputs += stage.check_outputs
            elif stage.kind == "quarto":
                outputs += stage.notebook_outputs
            elif stage.kind == "myst":
                outputs += stage.build_outputs
            sched_log = stage.scheduler_log_output
            if sched_log is not None:
                outputs.append(sched_log)

            # Build the set of current DVC output paths so we can detect stale
            # .gitignore entries from the previous version of the stage,
            # including synthesized outputs like LaTeX PDFs
            # An iterated stage's paths are templates, so each item's is
            # what Git sees
            def get_out_paths(dvc_stage: dict) -> list[str]:
                return [
                    p
                    for path in calkit.dvc.out_paths_from_stage(dvc_stage)
                    for p in _expand_matrix_path(
                        path, dvc_stage.get("matrix") or {}
                    )
                ]

            current_out_paths = set(get_out_paths(dvc_stage))
            # If this stage already existed, un-ignore any outputs that have
            # been renamed or removed so .gitignore does not accumulate stale
            # entries (e.g., after a capitalization change in the path)
            old_stage = existing_dvc_stages.get(stage_name, {})
            for old_path in get_out_paths(old_stage):
                if old_path not in current_out_paths:
                    calkit.git.ensure_path_is_not_ignored(
                        repo, path=_repo_rel(old_path)
                    )
            # Deal with any gitignore changes necessary
            for out in outputs:
                if not isinstance(out, PathOutput):
                    continue
                if stage.iterate_over is not None:
                    out_paths = _expand_matrix_path(
                        out.path.format(**format_dict),
                        dvc_stage.get("matrix") or {},
                    )
                else:
                    out_paths = [out.path]
                for out_path in out_paths:
                    if out.storage is None:
                        calkit.git.ensure_path_is_ignored(
                            repo, path=_repo_rel(out_path)
                        )
                    elif out.storage == "git":
                        calkit.git.ensure_path_is_not_ignored(
                            repo, path=_repo_rel(out_path)
                        )
                        if out_path.endswith(".ipynb"):
                            # A notebook stage's storage is declared here, in
                            # the pipeline, so a clean filter installed in the
                            # clone (nbstripout) must not overrule it by
                            # stripping the outputs back out on the way into
                            # Git. That would commit bytes that don't match
                            # what DVC hashed, with nothing showing as
                            # modified locally.
                            calkit.git.ensure_path_is_not_filtered(
                                repo, path=_repo_rel(out_path)
                            )
                    elif out.storage == "dvc-zip":
                        calkit.git.ensure_path_is_ignored(
                            repo, path=_repo_rel(out_path)
                        )
                        calkit.dvc.zip.add(out_path, is_stage_output=True)
        # What's left out of outputs, by DVC, and by Git for those it stores
        for out in stage.outputs or []:
            if isinstance(out, PathOutput) and out.ignore:
                patterns = out.get_ignore_patterns(wdir=stage.wdir)
                output_dvcignores += patterns
                if out.storage == "git":
                    output_gitignores += patterns
        # For LaTeX stages, warn on a latexmkrc/output_dir mismatch and keep
        # the generated aux files out of Git via a managed .gitignore block.
        # Globs (not per-file git check-ignore) keep this cheap for large
        # pipelines.
        if write and isinstance(stage, LatexStage):
            _warn_on_latexmkrc_out_dir_mismatch(stage, wdir=wdir)
            if manage_gitignore:
                _ensure_latex_aux_gitignore(stage, wdir=wdir)
    # Written whenever compiling writes, even for a status check, since what
    # .dvcignore excludes changes the hashes of outputs and package source
    if write:
        for fname, marker, lines in [
            (".dvcignore", "calkit output ignores", output_dvcignores),
            (".gitignore", "calkit output ignores", output_gitignores),
            (
                ".dvcignore",
                "calkit environment source ignores",
                env_dvcignores,
            ),
        ]:
            _write_managed_gitignore_block(
                os.path.join(wdir or ".", fname), marker=marker, lines=lines
            )
    # Now process any inputs from stage outputs
    for stage_name, stage in pipeline.stages.items():
        stage_output_paths: list[str] = []
        for i in stage.inputs:
            if isinstance(i, InputsFromStageOutputs):
                for out in get_stage_output_paths(
                    i.from_stage_outputs, reader=stage_name
                ):
                    if out not in dvc_stages[stage_name]["deps"]:
                        stage_output_paths.append(out)
                        dvc_stages[stage_name]["deps"].append(out)
        # What a document reads from a folder those stages make is covered
        if stage_output_paths and isinstance(stage, (LatexStage, TypstStage)):
            folders = tuple(p.rstrip("/") + "/" for p in stage_output_paths)
            found = set(stage.found_paths)
            dvc_stages[stage_name]["deps"] = [
                d
                for d in dvc_stages[stage_name]["deps"]
                if d not in found or not d.startswith(folders)
            ]
        # Stages generated from this one read these too, e.g., a latex
        # stage's diffs, but the paths are only known now
        if stage_output_paths:
            dvc_stages.update(
                stage.extra_dvc_stages(
                    revision_key=_stage_revision_key(wdir, stage),
                    extra_inputs=stage_output_paths,
                )
            )
    if write:
        dvc_yaml = existing_dvc_yaml
        existing_stages = existing_dvc_stages
        for stage_name, stage in existing_stages.items():
            # Preserve any existing stage not already in the new compilation
            # and not auto-generated (auto-generated stages are re-emitted
            # from scratch each time and must not be carried over).
            # A foreach stage keeps its description under 'do'
            desc = stage.get("desc") or stage.get("do", {}).get("desc") or ""
            if stage_name not in dvc_stages and not desc.startswith(
                "Automatically generated"
            ):
                dvc_stages[stage_name] = stage
        # Only what's written changes form; callers get the matrix form,
        # which everything that reads a compiled stage expects
        written_stages = {}
        lock_renames: dict[str, str] = {}
        for stage_name, stage in dvc_stages.items():
            written, renames = _name_table_items(stage)
            written_stages[stage_name] = written
            lock_renames |= {
                f"{stage_name}@{old}": f"{stage_name}@{new}"
                for old, new in renames.items()
            }
        dvc_yaml["stages"] = written_stages
        # A path a stage makes now isn't also added on its own, e.g., a
        # figure saved with DVC before its stage was, which DVC would refuse
        for overlap in calkit.dvc.get_stage_output_dvc_files(dvc_stages, wdir):
            if not calkit.dvc.record_stage_output_dvc_file(
                overlap, dvc_stages[overlap["stage"]], wdir
            ):
                warn(
                    f"Keeping {overlap['dvc_file']}: can't record its hash "
                    "in dvc.lock"
                )
                continue
            os.remove(os.path.join(wdir or ".", overlap["dvc_file"]))
            warn(
                f"Removed {overlap['dvc_file']}, since stage "
                f"'{overlap['stage']}' makes {overlap['path']} now"
            )
        dvc_yaml_fpath = os.path.join(wdir, "dvc.yaml") if wdir else "dvc.yaml"
        # A project with no stages for DVC needs no dvc.yaml to say so
        if written_stages or os.path.isfile(dvc_yaml_fpath):
            _dump_yaml_if_changed(dvc_yaml, dvc_yaml_fpath, verbose=verbose)
        _rename_lock_entries(lock_renames, wdir=wdir)
        # DVC errors out (FileIsGitIgnored) if dvc.lock is Git-ignored, so make
        # sure it isn't---this keeps both status and pipeline runs working
        calkit.dvc.ensure_dvc_lock_not_ignored(wdir)
    return dvc_stages


def get_concurrent_scheduler_stages(ck_info: dict) -> list[str]:
    """Return iterated scheduler stages eligible for concurrent submission.

    These are the ``iterate_over`` stages whose outer environment is a
    SLURM/PBS env. Their iterations are independent jobs, so Calkit submits
    them all at once and lets the cluster's own scheduler queue them; the
    scheduler, not Calkit, decides how many run simultaneously. Non-iterated
    stages keep DVC's normal serial repro.
    """
    from calkit.environments import COMPOSITE_ENV_SEP

    environments = ck_info.get("environments", {})
    stages = ck_info.get("pipeline", {}).get("stages", {})
    result: list[str] = []
    for name, stage in stages.items():
        if not isinstance(stage, dict) or not stage.get("iterate_over"):
            continue
        env_name = stage.get("environment", "")
        outer = env_name.split(COMPOSITE_ENV_SEP)[0]
        env = environments.get(outer, {})
        if env.get("kind") not in ("slurm", "pbs"):
            continue
        result.append(name)
    return result


def get_matrix_item_targets(
    stage_name: str, wdir: str | None = None
) -> tuple[list[str], list[str]]:
    """Resolve a matrix stage into its item targets and upstream targets.

    Uses the compiled DVC graph so DVC's own matrix naming and dependency
    resolution are the source of truth. Returns ``(item_targets,
    upstream_targets)`` where ``item_targets`` address each iteration
    (e.g. ``stage@a``) and ``upstream_targets`` are every stage the items
    depend on transitively, excluding the items themselves. In DVC's graph an
    edge points from a stage to the stage it depends on, so a node's
    dependencies are its networkx descendants.
    """
    import networkx as nx

    import calkit.dvc

    repo = calkit.dvc.get_dvc_repo(wdir)
    prefix = stage_name + "@"
    items = [
        s
        for s in repo.index.stages
        if (getattr(s, "name", None) or "").startswith(prefix)
    ]
    item_set = set(items)
    upstreams: set = set()
    for item in items:
        upstreams |= nx.descendants(repo.index.graph, item)
    upstreams -= item_set
    # Sort for a deterministic order (upstreams come from a set).
    return (
        sorted(s.addressing for s in items),
        sorted(s.addressing for s in upstreams),
    )


def get_targets_with_inputs(
    targets: list[str], wdir: str | None = None
) -> list[str]:
    """Return those of these DVC stages whose inputs are all there."""
    import calkit.dvc

    stages = {
        s.addressing: s for s in calkit.dvc.get_dvc_repo(wdir).index.stages
    }
    return [t for t in targets if all(dep.exists for dep in stages[t].deps)]


def reproduce_targets_concurrently(
    targets: list[str],
    max_workers: int,
    extra_args: list[str] | None = None,
    wdir: str | None = None,
    run_one: Callable[[str], int] | None = None,
) -> dict[str, int]:
    """Reproduce DVC targets concurrently, each in its own ``dvc repro``.

    Each target runs as ``dvc repro --single-item <target>`` in a separate
    process, so DVC's path-level rwlock keeps disjoint matrix items safe while
    they run in parallel. ``--single-item`` is required: without it two items
    sharing a stale upstream would both try to build it and one would fail
    with an rwlock "busy" error, so upstreams must already be built. Returns
    ``{target: returncode}``. ``run_one`` is injectable for testing.
    """
    import subprocess
    from concurrent.futures import ThreadPoolExecutor

    args = extra_args or []

    # Default runner shells out to an isolated `dvc repro --single-item`. Go
    # through `calkit dvc` rather than `dvc` directly so Calkit's DVC patches
    # (e.g. the ck:// remote scheme) are registered in the subprocess.
    # `--wait-for-lock` is a top-level DVC flag (must precede `repro`): each
    # subprocess briefly acquires the repo-level lock for its status check and
    # dvc.lock update, and DVC's 3s default timeout is too short when many
    # iterations race to acquire it at once.
    def _default_run_one(target: str) -> int:
        cmd = [
            sys.executable,
            "-m",
            "calkit",
            "dvc",
            "--wait-for-lock",
            "repro",
            "--single-item",
        ]
        cmd += args + [target]
        return subprocess.run(cmd, cwd=wdir).returncode

    runner = run_one if run_one is not None else _default_run_one
    results: dict[str, int] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_target = {
            executor.submit(runner, target): target for target in targets
        }
        for future, target in future_to_target.items():
            results[target] = future.result()
    return results


def translate_run_targets(
    targets: list[str],
    ck_info: dict | None = None,
) -> tuple[list[str], list[tuple[str, str | None]]]:
    """Translate calkit-style run targets to DVC-format targets.

    Supported shorthand forms:
    - ``subproject`` → ``subproject/dvc.yaml`` (inline) or
      the wrapper stage name (isolated, parent wrapper stage)
    - ``subproject:stage`` → ``subproject/dvc.yaml:stage`` (inline) or
      ``(sp_path, stage)`` in the second return value (isolated; must be run
      directly inside the subproject directory)
    - ``stage.diffs`` → every diff stage a latex stage generates
    - ``stage@item`` → ``stage[item]``, and ``stage`` → every item's, for an
      iterated stage finding paths, whose items compile to stages of their
      own

    A subproject is named by its path; a declared one, and a nested one
    whose directory name is unambiguous, by its directory name too.

    Any target that does not match a known subproject is passed through
    unchanged into the first return value.

    Returns
    -------
    tuple[list[str], list[tuple[str, str | None]]]
        ``(parent_dvc_targets, isolated_sp_targets)`` where
        ``isolated_sp_targets`` is a list of ``(sp_path, stage_or_None)``
        pairs that must be reproduced by chdiring into the subproject.
    """
    import calkit.latex
    import calkit.markdown

    def expand(target: str, info: dict, wdir: str | None = None) -> list[str]:
        """Turn a target standing for other stages into theirs."""
        stages = info.get("pipeline", {}).get("stages", {})
        # A markdown stage stands in for the stages its blocks declare
        md_path = calkit.markdown.get_markdown_stages(info).get(target)
        if md_path is not None:
            return calkit.markdown.get_stage_names(
                os.path.join(wdir, md_path) if wdir else md_path,
                target,
                pdf=bool(stages[target].get("pdf")),
            )
        # An iterated stage finding paths compiled to a stage per item
        stage_name, at, item_name = target.partition("@")
        stage = stages.get(stage_name)
        if stage_finds_paths(stage) and stage.get("iterate_over"):
            if at:
                return [get_item_stage_name(stage_name, item_name)]
            return [
                get_item_stage_name(stage_name, n)
                for n in get_iteration_items(
                    stage, params=info.get("parameters")
                )
            ]
        # A latex stage's diffs are separate DVC stages
        stage_name = target.removesuffix(calkit.latex.DIFFS_TARGET_SUFFIX)
        if stage_name == target or stage_name not in stages:
            return [target]
        names = calkit.latex.get_diff_stage_names(
            stage_name, stages[stage_name]
        )
        if not names:
            raise ValueError(f"Stage '{stage_name}' has no diffs to run")
        return names

    if ck_info is None:
        ck_info = calkit.load_calkit_info()
    # A subproject is named by its path, as status names its stages, and
    # one declared here by its directory name too
    sp_map: dict[str, str] = {}
    for sp_cfg in ck_info.get("subprojects", []):
        if not isinstance(sp_cfg, dict) or not sp_cfg.get("path"):
            continue
        sp = Path(sp_cfg["path"]).as_posix()
        sp_map[sp] = sp
        sp_map[Path(sp).name] = sp
    declared = set(sp_map.values())
    root_stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    # A nested one by its directory name too, when that's unambiguous
    nested_by_name: dict[str, list[str]] = {}
    for sp_wdir, _ in calkit.iter_projects(ck_info=ck_info):
        sp = Path(sp_wdir).as_posix()
        if sp != ".":
            sp_map.setdefault(sp, sp)
            if sp not in declared:
                nested_by_name.setdefault(Path(sp).name, []).append(sp)
    # Targets have to become the stages DVC actually knows about. Done
    # before subproject handling because a Markdown path contains no ':'
    # and so can't be a subproject shorthand.
    targets = [name for t in targets for name in expand(t, ck_info)]
    parent_targets: list[str] = []
    isolated_sp_targets: list[tuple[str, str | None]] = []
    for target in targets:
        if ":" in target:
            sp_part, stage_part = target.split(":", 1)
        else:
            sp_part = target
            stage_part = None
        nested = nested_by_name.get(sp_part, [])
        # A bare name is a stage of this project's before a nested
        # subproject's
        if (
            sp_part not in sp_map
            and nested
            and (stage_part or sp_part not in root_stages)
        ):
            if len(nested) > 1:
                raise ValueError(
                    f"'{sp_part}' could be any of the subprojects "
                    f"{', '.join(nested)}; name one by its path"
                )
            sp_map[sp_part] = nested[0]
        if sp_part not in sp_map:
            parent_targets.append(target)
            continue
        sp = sp_map[sp_part]
        # A nested subproject's stages are run by the nearest project with
        # its own DVC repo, which is the parent's unless one is isolated
        parts = sp.split("/")
        dvc_root = next(
            (
                d
                for d in (
                    "/".join(parts[:i]) for i in range(len(parts), 0, -1)
                )
                if os.path.isdir(os.path.join(d, ".dvc"))
            ),
            None,
        )
        if not stage_part:
            if dvc_root is None:
                parent_targets.append(f"{sp}/dvc.yaml")
            elif dvc_root != sp:
                rel = sp.removeprefix(f"{dvc_root}/")
                isolated_sp_targets.append((dvc_root, f"{rel}/dvc.yaml"))
            elif sp in declared:
                # The parent runs it through its wrapper stage
                parent_targets.append(Path(sp).name)
            else:
                isolated_sp_targets.append((sp, None))
            continue
        # A subproject's stages expand to its own
        sp_info = calkit.load_calkit_info(wdir=sp)
        for stage_name in expand(stage_part, sp_info, wdir=sp):
            if dvc_root is None:
                parent_targets.append(f"{sp}/dvc.yaml:{stage_name}")
            elif dvc_root == sp:
                isolated_sp_targets.append((sp, stage_name))
            else:
                rel = sp.removeprefix(f"{dvc_root}/")
                isolated_sp_targets.append(
                    (dvc_root, f"{rel}/dvc.yaml:{stage_name}")
                )
    return parent_targets, isolated_sp_targets


def get_upstream_stages(target: str, wdir: str | None = None) -> set[str]:
    """Get a stage's name plus the names of all stages it depends on.

    DVC already knows how to walk its own graph, including foreach/matrix
    groups and stages defined in subdirectories, so we let it collect the
    target with its dependencies rather than reimplementing the traversal.
    Names of generated foreach stages come back as ``stage@item``, and both
    ``calkit.yaml`` and ``dvc.yaml`` key off the base name, so we keep both.
    """
    import calkit.dvc

    dvc_yaml = calkit.dvc.read_pipeline(wdir or ".") or {}
    dvc_stages = dvc_yaml.get("stages") or {}
    dvc_targets = find_dvc_stage_names(target, dvc_stages) or [target]
    repo = calkit.dvc.get_dvc_repo(wdir)
    names = set()
    for dvc_target in dvc_targets:
        for stage in repo.stage.collect(dvc_target, with_deps=True):
            name = getattr(stage, "name", None)
            if name:
                names.add(name)
                names.add(get_calkit_stage_name(name))
    return names


def get_stages_to_gate(targets: list[str] | None) -> set[str] | None:
    """The stages a run of these targets can reach, or None for all."""
    if not targets:
        return None
    names: set[str] = set()
    try:
        for target in targets:
            names |= get_upstream_stages(target)
    except Exception:
        # E.g., a stage that isn't compiled yet
        return None
    return names


def get_upstream_stages_by_project(
    targets: list[str], ck_info: dict | None = None
) -> dict[str, set[str] | None] | None:
    """Get the names of the targets' stages and those upstream of them,
    keyed by the directory of the project defining them, relative to this
    one, e.g., ``{".": {"fit@py-b", "prep", "sub"}, "sub": None}``.

    A directory maps to None when all its stages are upstream, e.g., an
    isolated subproject whose wrapper stage is, and is left out when none
    are.

    Returns None if they can't be found, e.g., for a stage not compiled yet.
    """
    from copy import deepcopy

    import calkit.dvc

    def add(stages: Iterable[Any], root: str) -> None:
        for stage in stages:
            name = getattr(stage, "name", None)
            if not name:
                continue
            project = Path(
                os.path.relpath(os.path.dirname(stage.path), root)
            ).as_posix()
            wdir = Path(os.path.relpath(stage.wdir, root)).as_posix()
            # An isolated subproject's wrapper stage runs its whole pipeline,
            # unlike another stage working in its directory
            if (
                getattr(stage, "cmd", None) == SUBPROJECT_WRAPPER_CMD
                and wdir != project
                and os.path.isdir(os.path.join(root, wdir, ".dvc"))
            ):
                stages_by_project[wdir] = None
            if project not in stages_by_project:
                stages_by_project[project] = set()
            names = stages_by_project[project]
            # An iterated stage's item alone, since its siblings may run in
            # other environments
            if names is not None:
                names.add(name)

    stages_by_project: dict[str, set[str] | None] = {}
    root = os.getcwd()
    try:
        parent_targets, isolated_targets = translate_run_targets(
            deepcopy(targets), ck_info=ck_info
        )
        repo = calkit.dvc.get_dvc_repo()
        for target in parent_targets:
            add(repo.stage.collect(target, with_deps=True), root)
        # An isolated subproject's targets are run from its own directory
        for sp, sp_target in isolated_targets:
            if sp_target is None:
                stages_by_project[sp] = None
                continue
            os.chdir(sp)
            try:
                sp_repo = calkit.dvc.get_dvc_repo()
                add(sp_repo.stage.collect(sp_target, with_deps=True), root)
            finally:
                os.chdir(root)
    except Exception:
        return None
    return stages_by_project


def get_stages_that_would_run(
    stage_names: Iterable[str], force: bool = False, single_item: bool = False
) -> set[str]:
    """Of these stages, the ones a run would reproduce, by name.

    That's every one with ``force``, or else those out of date, or after
    one that is, since a stage that runs may change what they read, unless
    ``single_item`` says the stages before them won't run. An item can be
    named as it's shown, e.g., ``fit@a``, whatever it compiled to.
    """
    from dvc.exceptions import DvcException

    import calkit.dvc

    stage_names = set(stage_names)
    if force or not stage_names:
        return stage_names
    repo = calkit.dvc.get_dvc_repo()
    # A stage DVC doesn't have, e.g., one not compiled, can't run
    upstream = {}
    dvc_targets = []
    addresses = [s.addressing for s in repo.index.stages]
    for name in stage_names:
        for dvc_name in find_dvc_stage_names(name, addresses) or [name]:
            try:
                stages = repo.stage.collect(
                    dvc_name, with_deps=not single_item
                )
            except DvcException:
                continue
            upstream.setdefault(name, set()).update(
                s.addressing for s in stages
            )
            dvc_targets.append(dvc_name)
    if not upstream:
        return set()
    stale = set(repo.status(targets=dvc_targets, with_deps=not single_item))
    return {name for name, found in upstream.items() if found & stale}


def get_stages_in_repro(
    targets: list[str] | None = None,
    recursive: bool = False,
    pipeline: bool = False,
    all_pipelines: bool = False,
    downstream: bool = False,
    single_item: bool = False,
    glob: bool = False,
) -> set[str]:
    """The stages ``dvc repro`` would reach with these arguments, whether or
    not they're out of date, by address, e.g., ``sub/dvc.yaml:fit``.

    They're planned as DVC plans them, so a selector, e.g., ``downstream``,
    reaches what it does there.
    """
    from dvc.dvcfile import PROJECT_FILE
    from dvc.repo.reproduce import (
        collect_stages,
        get_active_graph,
        plan_repro,
    )

    import calkit.dvc

    repo = calkit.dvc.get_dvc_repo()
    if all_pipelines or pipeline:
        single_item = False
        downstream = False
    stages = []
    if not all_pipelines:
        stages = collect_stages(
            repo, targets or [PROJECT_FILE], recursive=recursive, glob=glob
        )
    if not single_item:
        stages = plan_repro(
            get_active_graph(repo.index.graph),
            stages,
            pipeline=pipeline,
            downstream=downstream,
        )
    return {stage.addressing for stage in stages}


def stages_by_output(
    ck_info: dict | None = None, wdir: str | None = None
) -> dict[str, list[str]]:
    """Map each pipeline output path to the stages that write it.

    Keyed the way the paths are written in ``calkit.yaml``, relative to the
    project, with each stage's own ``wdir`` folded in. Subprojects' stages
    are included under their qualified names, as ``calkit status`` names
    them. An iterated stage's outputs are keyed by their templates, e.g.,
    ``results/{case}.csv``.
    """
    base = os.path.normpath(wdir) if wdir else "."
    out: dict[str, list[str]] = {}
    for project_wdir, info in calkit.iter_projects(ck_info=ck_info, wdir=wdir):
        project = Path(os.path.relpath(project_wdir, base)).as_posix()
        stages = ((info.get("pipeline") or {}).get("stages") or {}).items()
        for name, stage in stages:
            if not isinstance(stage, dict):
                continue
            paths = [
                o.get("path") if isinstance(o, dict) else o
                for o in stage.get("outputs") or []
            ]
            paths += get_map_paths_outputs(stage)
            prefix = posixpath.join(
                "" if project == "." else project, stage.get("wdir") or ""
            )
            # Cell outputs' paths already include the stage's wdir
            cell_outputs = [
                posixpath.join("" if project == "." else project, p)
                for p in get_cell_output_paths(stage, info)
            ]
            for path in paths + cell_outputs:
                if not isinstance(path, str) or not path:
                    continue
                full = (
                    posixpath.normpath(path)
                    if path in cell_outputs
                    else posixpath.normpath(posixpath.join(prefix, path))
                )
                qualified = calkit.qualify_with_project(project, name)
                out.setdefault(full, []).append(qualified)
    return out


def list_artifacts(
    kind: str,
    ck_info: dict | None = None,
    wdir: str | None = None,
    declared_only: bool = False,
    status: bool = False,
    pending_extensions: Iterable[str] | None = None,
) -> list[dict]:
    """The project's artifacts of one kind, declared then auto-detected.

    Detection only finds files that exist, so with ``pending_extensions``,
    pipeline outputs of those types that haven't been written yet are
    listed too. Each entry is annotated as by ``annotate_artifacts``.
    """
    import calkit.detect

    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir)
    declared = [o for o in ck_info.get(kind) or [] if isinstance(o, dict)]
    entries = [{**o, "detected": False} for o in declared]
    if not declared_only:
        listed = {o.get("path") for o in declared}
        found = calkit.detect.detect_project_artifacts(
            wdir=wdir, ck_info=ck_info
        )
        found_paths = found.get(kind, [])
        if kind == "figures":
            found_paths = found_paths + get_figure_paths_with_origins(ck_info)
        for path in found_paths:
            if path not in listed:
                entries.append({"path": path, "detected": True})
                listed.add(path)
        extensions = set(pending_extensions or [])
        by_output = stages_by_output(ck_info=ck_info, wdir=wdir)
        for path in sorted(by_output) if extensions else []:
            # A template stands for files only the stage's run names
            if (
                path not in listed
                and "{" not in path
                and os.path.splitext(path)[1].lower() in extensions
            ):
                entries.append({"path": path, "detected": True})
    return annotate_artifacts(
        entries, ck_info=ck_info, wdir=wdir, status=status
    )


# A pipeline artifact's status, worst first, so one written by more than
# one stage reports the one worth acting on
ARTIFACT_STATUSES = ["not built", "stale", "up to date"]


def annotate_artifacts(
    artifacts: list[dict],
    ck_info: dict | None = None,
    wdir: str | None = None,
    status: bool = False,
) -> list[dict]:
    """Add each artifact's producing stages, and whether they're current.

    Mutates and returns ``artifacts``, which are entries carrying a
    ``path``. Asking for ``status`` queries DVC, which costs the same prep
    ``calkit status`` does, so it's left to the caller to ask for.
    """
    root = wdir or os.getcwd()
    by_output = stages_by_output(ck_info=ck_info, wdir=wdir)
    # An iterated stage's output template matches what each iteration
    # writes, the way preprocessing matches it
    templates = [
        (compile_output_template(path), stages)
        for path, stages in by_output.items()
        if "{" in path
    ]
    stale: set[str] = set()
    if status:
        # The same prep 'calkit status' does, since compiling the pipeline
        # and cleaning notebooks both change whether a stage is stale
        state = get_status(ck_info=ck_info, wdir=wdir)
        if state.errors:
            raise RuntimeError("; ".join(state.errors))
        # Iterations are named 'stage@item', and an output is matched to
        # its stage rather than to one iteration, and what reads an
        # out-of-date stage's outputs is rebuilt with it
        stale = get_downstream_stage_names(
            {n.split("@")[0] for n in state.stale_stage_names}, wdir=wdir
        )
    for artifact in artifacts:
        path = artifact.get("path") or ""
        artifact["exists"] = os.path.exists(os.path.join(root, path))
        stages = list(by_output.get(path, []))
        for pattern, names in templates:
            if pattern.match(path):
                stages += [n for n in names if n not in stages]
        if stages:
            artifact["stages"] = stages
        if not status:
            continue
        if not stages:
            artifact["status"] = "not from the pipeline"
            continue
        worst = "up to date"
        for stage in stages:
            if not artifact["exists"]:
                current = "not built"
            elif stage in stale:
                current = "stale"
            else:
                current = "up to date"
            if ARTIFACT_STATUSES.index(current) < ARTIFACT_STATUSES.index(
                worst
            ):
                worst = current
        artifact["status"] = worst
    return artifacts


def read_artifact_at_ref(
    path: str, ref: str, wdir: str | None = None
) -> bytes:
    """A pipeline artifact's contents at a Git ref.

    Read from the Git blob where Git holds the artifact, and from the DVC
    cache, by the hash ``dvc.lock`` recorded at that ref, where it doesn't.
    """
    import calkit.dvc
    import calkit.git

    repo = calkit.git.get_repo()
    rel = _repo_relpath(repo, path, wdir)
    blob = calkit.git.read_at_ref(repo, ref, rel)
    if blob is not None:
        return blob
    lock, _ = _lock_stages_at_ref(repo, ref, wdir)
    recorded = {
        out.get("md5")
        for stage in lock.values()
        for out in stage.get("outs") or []
        if isinstance(out, dict) and out.get("path") == rel and out.get("md5")
    }
    if not recorded:
        raise FileNotFoundError(
            f"{rel} is neither in Git at {ref} nor an output in its dvc.lock"
        )
    root = str(repo.working_dir)
    cached = next(
        (
            c
            for c in (calkit.dvc.cache_path(md5, root) for md5 in recorded)
            if c
        ),
        None,
    )
    if cached is None:
        raise FileNotFoundError(
            f"{rel} at {ref} is tracked by DVC and isn't in the local "
            f"cache; fetch it with 'calkit dvc fetch --rev {ref} {rel}'"
        )
    with open(cached, "rb") as f:
        return f.read()


def artifact_status_at_ref(
    path: str, ref: str, wdir: str | None = None
) -> dict[str, Any]:
    """Whether a pipeline artifact was up to date at a Git ref.

    DVC answers this for the working tree by hashing what's on disk, and at
    an old commit there is nothing on disk to hash, so this reconstructs it
    from the record that ref does carry. A stage's ``dvc.lock`` entry
    stores the hash of every dependency as of its last run, so comparing
    those against that commit's own contents says whether the stage had
    been run since its inputs last changed. Dependencies written by another
    stage are compared against that stage's recorded output hashes, which
    covers the ones Git does not hold.

    What can't be checked is counted in ``unverifiable`` rather than
    assumed current: a directory hash, or a file that is neither in Git at
    that ref nor produced by another stage.
    """
    import hashlib

    import calkit.git

    def blob_md5s(dep_path: str) -> set[str] | None:
        # DVC hashed the working tree, which can have CRLF where Git holds
        # LF, e.g., with core.autocrlf on Windows, so either ending counts
        blob = calkit.git.read_at_ref(repo, ref, dep_path)
        if blob is None:
            return None
        variants = {blob}
        if b"\0" not in blob:
            lf = blob.replace(b"\r\n", b"\n")
            variants |= {lf, lf.replace(b"\n", b"\r\n")}
        return {hashlib.md5(v).hexdigest() for v in variants}

    repo = calkit.git.get_repo()
    rel = _repo_relpath(repo, path, wdir)
    lock, defined = _lock_stages_at_ref(repo, ref, wdir)
    produced: dict[str, set[str]] = {}
    for stage in lock.values():
        for out in stage.get("outs") or []:
            if isinstance(out, dict) and out.get("path") and out.get("md5"):
                produced.setdefault(out["path"], set()).add(out["md5"])
    stages = [
        name
        for name, stage in lock.items()
        if rel in {o.get("path") for o in stage.get("outs") or []}
    ]
    if not stages:
        return {
            "status": "not from the pipeline",
            "reasons": [f"no dvc.lock stage at {ref} writes {rel}"],
            "unverifiable": 0,
        }
    # What dvc.yaml declares there, so a stage whose definition moved on
    # without being re-run is stale even with every input untouched
    declared = {
        name: stage.get("cmd")
        for name, stage in defined.items()
        if isinstance(stage, dict)
    }
    reasons: list[str] = []
    unverifiable = 0
    for name in stages:
        stage = lock[name]
        for dep in stage.get("deps") or []:
            recorded, dep_path = dep.get("md5"), dep.get("path")
            if not dep_path:
                continue
            if produced.get(dep_path):
                if recorded not in produced[dep_path]:
                    reasons.append(
                        f"{name}: {dep_path} was rewritten by the stage "
                        "that produces it after this one last ran"
                    )
                continue
            if not recorded or recorded.endswith(".dir"):
                unverifiable += 1
                continue
            parsed = calkit.file_parts.parse_path(dep_path)
            if parsed is not None and calkit.file_parts.is_from_source(
                *parsed[:2]
            ):
                # Never committed, but its file can be
                source, section, _ = parsed
                blob = calkit.git.read_at_ref(
                    repo, ref, posixpath.normpath(source)
                )
                if blob is None:
                    unverifiable += 1
                    continue
                try:
                    md5 = calkit.file_parts.get_md5(
                        calkit.file_parts.read_source(blob, source), section
                    )
                except ValueError:
                    md5 = None
                if recorded != md5:
                    shown = calkit.file_parts.describe([dep_path])[0]
                    reasons.append(f"{name}: {shown} changed after it ran")
                continue
            committed = blob_md5s(dep_path)
            if committed is None:
                unverifiable += 1
            elif recorded not in committed:
                reasons.append(f"{name}: {dep_path} changed after it ran")
        if name in declared and declared[name] != stage.get("cmd"):
            reasons.append(f"{name}: dvc.yaml defines a different command")
        for out in stage.get("outs") or []:
            if out.get("path") != rel:
                continue
            committed = blob_md5s(rel)
            if committed is not None and out.get("md5") not in committed:
                reasons.append(
                    f"{name}: {rel} was committed with different contents "
                    "than the run produced"
                )
    return {
        "status": "stale" if reasons else "up to date",
        "stages": stages,
        "reasons": reasons,
        "unverifiable": unverifiable,
    }


def _lock_stages_at_ref(
    repo: Any, ref: str, wdir: str | None
) -> tuple[dict[str, dict], dict[str, Any]]:
    """``dvc.lock``'s stages at a ref with repo-relative paths, and
    ``dvc.yaml``'s.

    A lock records paths relative to its stage's ``wdir``, which only
    ``dvc.yaml`` says.
    """
    import io

    import calkit.dvc
    import calkit.git

    def rebase(entries: Any, base: str) -> list:
        return [
            {**e, "path": posixpath.normpath(posixpath.join(base, e["path"]))}
            if isinstance(e, dict) and isinstance(e.get("path"), str)
            else e
            for e in entries or []
        ]

    project = _repo_relpath(repo, ".", wdir)
    defined: dict[str, Any] = {}
    blob = calkit.git.read_at_ref(
        repo, ref, _repo_relpath(repo, "dvc.yaml", wdir)
    )
    if blob is not None:
        compiled = calkit.ryaml.load(io.StringIO(blob.decode())) or {}
        if isinstance(compiled, dict):
            defined = dict(compiled.get("stages") or {})
    stages: dict[str, dict] = {}
    for name, stage in calkit.dvc.read_lock_stages_at_ref(ref, wdir).items():
        if not isinstance(stage, dict):
            continue
        # An iteration, 'stage@item', is defined under 'do' of its stage
        definition = defined.get(str(name).split("@")[0])
        if isinstance(definition, dict) and isinstance(
            definition.get("do"), dict
        ):
            definition = definition["do"]
        stage_wdir = (
            definition.get("wdir") if isinstance(definition, dict) else None
        )
        base = posixpath.join(project, str(stage_wdir or ""))
        stages[name] = {
            **stage,
            "deps": rebase(stage.get("deps"), base),
            "outs": rebase(stage.get("outs"), base),
        }
    return stages, defined


def _repo_relpath(repo: Any, path: str, wdir: str | None) -> str:
    full = os.path.join(wdir or os.getcwd(), path)
    return os.path.relpath(full, str(repo.working_dir)).replace(os.sep, "/")

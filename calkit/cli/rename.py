"""CLI for renaming objects, updating what refers to them."""

from __future__ import annotations

import contextlib
import json
import os
import posixpath
import re
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from typing_extensions import Annotated

import calkit
from calkit.cli import (
    AliasGroup,
    complete_environment_names,
    complete_stage_names,
    raise_error,
    warn,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    import git


class RenameGroup(AliasGroup):
    """Takes two paths without a subcommand, e.g., ``calkit mv a.txt b.txt``,
    as ``calkit mv path a.txt b.txt``.
    """

    default_command = "path"

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        if args and args[0] not in ctx.help_option_names:
            # Every option is a flag, so what isn't one is a name
            names = [
                i for i, a in enumerate(args) if a == "--" or a[:1] != "-"
            ]
            first = args[names[0]] if names else "--"
            # Something named like a subcommand is a path when there's only
            # room for it and where to move it, e.g., 'calkit mv stage a'
            is_path = len(names) == 2 and os.path.lexists(first)
            if first == "--" or is_path or not self.get_command(ctx, first):
                if len(names) == 3 and first != "--" and not is_path:
                    ctx.fail(
                        f"Can't rename a '{first}', only a path, subproject, "
                        "stage, or environment"
                    )
                args = [self.default_command, *args]
            else:
                i = names[0]
                args = [first, *args[:i], *args[i + 1 :]]
        rest: list[str] = super().parse_args(ctx, args)
        return rest


rename_app = typer.Typer(
    cls=RenameGroup,
    no_args_is_help=True,
    subcommand_metavar="[COMMAND] OLD NEW",
)

# The job name in the command Calkit compiles for a stage a scheduler runs,
# e.g., 'calkit scheduler batch --name plot@1 ...'
SCHEDULER_NAME_RE = re.compile(
    r"^(?P<start>calkit [\w-]+ batch --name )(?P<name>[^\s'\"]+)"
)

# The stage's name in the command Calkit compiles to detect its inputs
DETECT_INPUTS_NAME_RE = re.compile(
    r"^(?P<start>calkit detect stage-inputs )(?P<name>[^\s'\"]+)"
)

# Where a Calkit command names an environment, e.g., 'calkit xenv -n py',
# after skipping any value it passes on, e.g., '--setup "echo -n py"'
ENV_FLAG_RE = re.compile(
    r"(?<!\S)(?:"
    r"(?P<passed>--(?:filter-arg|latexmk-arg|latexdiff-arg|option|setup)"
    r"(?: +|=)(?:'[^']*'|\"[^\"]*\"|[^\s'\"])+)"
    r"|(?P<flag>(?:-n|-e|--environment|--env|--filter-env)(?: +|=))"
    r"(?P<env>[^\s'\"]+))"
)


def _edit_calkit_args(cmd: str, edit: Callable[[str], str]) -> str:
    """Edit the parts of a stage's recorded command that are Calkit's own,
    e.g., 'calkit xenv -n py --', and not the command it runs.

    A Calkit command runs what follows its ``--``, which is Calkit's too
    only if it's another Calkit command, e.g., a scheduler's job running
    ``calkit xenv``.
    """
    parts = re.split(r"(\s--(?=\s|$))", cmd)
    for i in range(0, len(parts), 2):
        if not parts[i].lstrip().startswith("calkit "):
            break
        parts[i] = edit(parts[i])
    return "".join(parts)


def _get_pathspec(path: str) -> str:
    """How to name exactly one path to Git, which otherwise takes, e.g.,
    ``run[1].csv`` as a pattern."""
    return ":(literal)" + os.path.abspath(path)


def _get_repo(commit: bool) -> git.Repo:
    """The repo to rename something in, if Git can commit it on its own."""
    import git as gitpython

    import calkit.git

    try:
        repo = calkit.git.get_repo()
    except gitpython.InvalidGitRepositoryError:
        raise_error("Not in a Git repo")
    for name, what in [
        ("MERGE_HEAD", "merge"),
        ("CHERRY_PICK_HEAD", "cherry-pick"),
    ]:
        if commit and os.path.exists(os.path.join(repo.git_dir, name)):
            raise_error(f"Finish the {what} first, or use --no-commit")
    return repo


def _commit_paths(
    repo: git.Repo,
    paths: list[str],
    message: str,
    new_paths: list[str] | None = None,
) -> bool:
    """Commit what changed at project paths, and nothing else staged,
    returning whether nothing went wrong, e.g., in a pre-commit hook.

    Parameters
    ----------
    repo : git.Repo
        The project's repo.
    paths : list[str]
        Paths relative to the working directory, staged if Git tracks them,
        including folders, which cover what's in them, and paths staged
        already, e.g., by ``git mv``.
    message : str
        The commit message.
    new_paths : list[str], optional
        Paths to stage whether Git tracks them yet or not, unless they're
        ignored, e.g., a file written for the first time.
    """
    import git as gitpython

    abs_paths = [os.path.abspath(p) for p in paths]
    abs_new_paths = [os.path.abspath(p) for p in new_paths or []]
    # Only what Git tracks is staged, since what isn't was left out on
    # purpose, or is ignored
    for path in abs_paths:
        with contextlib.suppress(gitpython.GitCommandError):
            repo.git.add("--update", "--", _get_pathspec(path))
    for path in abs_new_paths:
        with contextlib.suppress(gitpython.GitCommandError):
            repo.git.add("--all", "--", _get_pathspec(path))
    pathspec = [
        _get_pathspec(p) for p in dict.fromkeys(abs_paths + abs_new_paths)
    ]
    # Without paths, the diff would name everything staged, e.g., what the
    # user staged for something else
    if not pathspec:
        return True

    def get_staged(*args: str) -> list[str]:
        staged = repo.git.diff(
            "--staged", "--name-only", "--no-renames", "-z", *args
        )
        return [p for p in staged.split("\0") if p]

    staged_paths = get_staged("--", *pathspec)
    if staged_paths:
        # What's staged is committed as it is if there's nothing else, since
        # given paths, Git misses a name changing only its case where case is
        # ignored
        cmd = ["-m", message]
        if set(get_staged()) != set(staged_paths):
            top_dir = str(repo.working_tree_dir)
            cmd += ["--"] + [
                _get_pathspec(os.path.join(top_dir, p)) for p in staged_paths
            ]
        try:
            repo.git.commit(*cmd)
        except gitpython.GitCommandError as e:
            warn(f"Changes were made and staged, but not committed: {e}")
            return False
        left = get_staged("--", *pathspec)
        if left:
            warn(f"Some changes are still staged: {', '.join(left)}")
            return False
    return True


def _rename_key(mapping: dict, old: str, new: str) -> None:
    """Rename a key in place, keeping its position and comments."""
    keys = list(mapping)
    position = keys.index(old)
    value = mapping[old]
    comments = getattr(mapping, "ca", None)
    comment = comments.items.pop(old, None) if comments is not None else None
    del mapping[old]
    if hasattr(mapping, "insert"):
        mapping.insert(position, new, value)
    else:
        rest = {k: mapping.pop(k) for k in keys[position + 1 :]}
        mapping[new] = value
        mapping.update(rest)
    if comment is not None and comments is not None:
        comments.items[new] = comment


def _replace_path(text: str, old_path: str, new_path: str) -> str:
    """Replace a project path, or one under it, wherever it's written in
    text, e.g., a command, including after ``../``."""
    return re.sub(
        rf"(?<![\w.-]){re.escape(old_path)}(?![\w.@-])",
        lambda _: new_path,
        text,
    )


def _move_paths(
    repo: git.Repo, moves: list[tuple[str, str]], dry_run: bool
) -> list[str]:
    """Move files Calkit keeps for something renamed, with Git if it tracks
    them, returning the paths that changed.

    Each is moved only if it exists, and isn't replaced if its new path
    does.
    """
    changed = []
    verb = "Would move" if dry_run else "Moved"
    for src, dst in moves:
        if not os.path.lexists(src):
            continue
        # The same file under both names, where case is ignored
        same_file = (
            src.lower() == dst.lower()
            and os.path.lexists(dst)
            and os.path.samestat(os.lstat(src), os.lstat(dst))
        )
        if os.path.lexists(dst) and not same_file:
            continue
        tracked = bool(repo.git.ls_files("--", _get_pathspec(src)))
        how = " with Git" if tracked else ""
        typer.echo(f"{verb} {src} to {dst}{how}")
        changed += [src, dst]
        if dry_run:
            continue
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        if tracked and same_file:
            # Git can't change only the case of a name there
            tmp_path = os.path.abspath(dst + ".calkit-mv")
            repo.git.mv(os.path.abspath(src), tmp_path)
            repo.git.mv(tmp_path, os.path.abspath(dst))
        elif tracked:
            repo.git.mv(os.path.abspath(src), os.path.abspath(dst))
        else:
            shutil.move(src, dst)
        # E.g., the entry DVC writes for a log it stores
        ignore_path = posixpath.join(posixpath.dirname(src), ".gitignore")
        old_line = "/" + posixpath.basename(src)
        if not tracked and os.path.isfile(ignore_path):
            with open(ignore_path, encoding="utf-8") as f:
                lines = f.read().split("\n")
            if old_line in lines:
                new_line = "/" + posixpath.basename(dst)
                lines = [new_line if n == old_line else n for n in lines]
                calkit.write_text(ignore_path, "\n".join(lines))
                changed.append(ignore_path)
    return changed


def _move_input_paths(
    stages: dict, moves: list[tuple[str, str]]
) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Point stages' inputs that are files Calkit keeps for something renamed
    to where they're moved, in place.

    Returns each changed, as where it is and its path before and after, and
    warnings for the commands that name one, which may not mean the same.
    """

    references = []
    hints = []
    for name, stage in stages.items():
        if not isinstance(stage, dict):
            continue
        wdir = stage.get("wdir") or ""
        inputs: Any = stage.get("inputs")
        for i, item in enumerate(inputs if isinstance(inputs, list) else []):
            node: Any = item if isinstance(item, dict) else inputs
            key: Any = "path" if isinstance(item, dict) else i
            path = node.get("path") if isinstance(node, dict) else item
            if not isinstance(path, str):
                continue
            full = posixpath.normpath(posixpath.join(wdir, path))
            for src, dst in moves:
                moved = calkit.get_moved_path(full, src, dst)
                if moved is None:
                    continue
                node[key] = posixpath.relpath(moved, wdir or ".")
                loc = f"pipeline.stages.{name}.inputs[{i}]"
                references.append((loc, path, node[key]))
                break
        command = stage.get("command")
        for src, _ in moves:
            if (
                isinstance(command, str)
                and _replace_path(command, src, "") != command
            ):
                hints.append(
                    f"Stage '{name}' has {src} in its command; change it if "
                    "it refers to what moved"
                )
    return references, hints


def _get_new_cmds(
    old_info: dict, new_info: dict, rename_stage: Callable[[str], str]
) -> dict[str, str]:
    """What the commands stages compile to become once something is renamed,
    checking that they still compile before anything is changed.

    Leaves out iterated stages, whose items' commands DVC fills in.
    """
    import calkit.pipeline

    try:
        old_stages = calkit.pipeline.to_dvc(
            ck_info=old_info, manage_gitignore=False
        )
    except Exception:
        # Couldn't be compiled to begin with
        return {}
    try:
        new_stages = calkit.pipeline.to_dvc(
            ck_info=new_info, manage_gitignore=False
        )
    except Exception as e:
        raise_error(f"The pipeline wouldn't compile after renaming: {e}")
    cmds = {}
    for name, stage in old_stages.items():
        old_cmd = stage.get("cmd")
        new_cmd = (new_stages.get(rename_stage(name)) or {}).get("cmd")
        if (
            isinstance(old_cmd, str)
            and isinstance(new_cmd, str)
            and "${" not in old_cmd
        ):
            cmds[old_cmd] = new_cmd
    return cmds


def _update_superproject(project_dir: str) -> list[str]:
    """Compile the pipeline of the project one is a subproject of, if any,
    after renaming something in it, returning the files written."""
    superproject_dir = calkit.get_superproject_dir(project_dir)
    if superproject_dir is None:
        return []
    changed = []
    if os.path.isfile(os.path.join(superproject_dir, "dvc.yaml")):
        with calkit.in_project(superproject_dir):
            _compile_pipeline(calkit.load_calkit_info())
        changed.append(os.path.join(superproject_dir, "dvc.yaml"))
    if os.path.isdir(os.path.join(project_dir, ".dvc")):
        warn(
            "The project this is a subproject of will check it again the next "
            "time it's run, since it has its own DVC repo"
        )
    return changed


def _warn_if_verified(ck_info: dict) -> None:
    if any(
        isinstance(q, dict) and q.get("verifications")
        for q in ck_info.get("questions") or []
    ):
        warn(
            "Verified answers may need verifying again, since stages and "
            "environments are recorded by name"
        )


def _split_project_name(project_dir: str, name: str) -> tuple[str, str]:
    """The folder of the project something is in and its name there, given
    how Calkit shows it, e.g., ``sub:plot`` for a subproject's stage."""
    folder, sep, own_name = name.rpartition(":")
    sub_dir = os.path.join(project_dir, folder)
    if sep and os.path.isfile(os.path.join(sub_dir, "calkit.yaml")):
        return sub_dir, own_name
    return project_dir, name


def _update_run_records(
    rename_stage: Callable[[str], str],
    edit_cmd: Callable[[str], str],
    edit_path: Callable[[str], str],
    dry_run: bool,
    edit_run: Callable[[dict], bool] | None = None,
) -> list[str]:
    """Rename and edit the stages ``dvc.lock`` and ``.calkit/stage-runs.json``
    record running, so they're still up to date once what they refer to is
    renamed, returning the files that changed.

    A run's recorded ``dvc.lock`` hash is updated only if it matched before,
    so a run that didn't still doesn't.

    Parameters
    ----------
    rename_stage : Callable[[str], str]
        A stage's name in the records after the rename, e.g., ``plot@1``.
    edit_cmd : Callable[[str], str]
        A stage's command after the rename.
    edit_path : Callable[[str], str]
        A dependency's or output's path after the rename.
    dry_run : bool
        Whether to only say what would change.
    edit_run : Callable[[dict], bool], optional
        Edits a run record in place, returning whether it changed it.
    """
    import ruamel.yaml

    import calkit.dvc
    import calkit.pipeline

    changed = []
    # Written the way DVC writes it
    lock_yaml = ruamel.yaml.YAML()
    lock_yaml.default_flow_style = False
    lock_hashes: dict[str, tuple[str, str]] = {}
    verb = "Would update" if dry_run else "Updated"
    if os.path.isfile("dvc.lock"):
        with open("dvc.lock", encoding="utf-8") as f:
            lock = lock_yaml.load(f) or {}
        stages = lock.get("stages") or {}
        lock_changed = False
        for name in list(stages):
            entry = stages[name]
            if not isinstance(entry, dict):
                continue
            # A subproject's names and paths are its own
            if entry.get("cmd") == calkit.pipeline.SUBPROJECT_WRAPPER_CMD:
                continue
            old_hash = calkit.dvc.stage_lock_hash(entry)
            if isinstance(entry.get("cmd"), str):
                entry["cmd"] = edit_cmd(entry["cmd"])
            for key in ("deps", "outs"):
                for item in entry.get(key) or []:
                    if isinstance(item, dict) and isinstance(
                        item.get("path"), str
                    ):
                        item["path"] = edit_path(item["path"])
            new_hash = calkit.dvc.stage_lock_hash(entry)
            new_name = rename_stage(name)
            lock_hashes[name] = (old_hash, new_hash)
            if new_name != name:
                _rename_key(stages, name, new_name)
            if new_name != name or new_hash != old_hash:
                lock_changed = True
        if lock_changed:
            typer.echo(f"{verb} dvc.lock")
            changed.append("dvc.lock")
            if not dry_run:
                with open("dvc.lock", "w", encoding="utf-8") as f:
                    lock_yaml.dump(lock, f)
    runs = calkit.read_stage_runs()
    runs_changed = False
    for name in list(runs):
        run = runs[name]
        if not isinstance(run, dict):
            continue
        old_hash, new_hash = lock_hashes.get(name, ("", ""))
        # One attested to keeps the last that was really run
        for record in (run, run.get("last_run")):
            if not isinstance(record, dict):
                continue
            if (
                record.get("dvc_lock_hash") == old_hash
                and new_hash != old_hash
            ):
                record["dvc_lock_hash"] = new_hash
                runs_changed = True
            if edit_run is not None and edit_run(record):
                runs_changed = True
        new_name = rename_stage(name)
        if new_name != name:
            runs[new_name] = runs.pop(name)
            runs_changed = True
    if runs_changed:
        runs_path = calkit.STAGE_RUNS_FPATH.replace(os.sep, "/")
        typer.echo(f"{verb} {runs_path}")
        changed.append(runs_path)
        if not dry_run:
            # Sorted, as they're written after a run
            with open(calkit.STAGE_RUNS_FPATH, "w", encoding="utf-8") as f:
                json.dump(dict(sorted(runs.items())), f, indent=2)
    return changed


def _compile_pipeline(ck_info: dict) -> list[str]:
    """Compile the pipeline into dvc.yaml for what was renamed, returning
    the files written."""
    import calkit.pipeline

    try:
        calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    except Exception as e:
        warn(f"Couldn't compile the pipeline: {e}")
        return []
    return ["dvc.yaml"] if os.path.isfile("dvc.yaml") else []


@rename_app.command(name="path")
def rename_path(
    src: Annotated[str, typer.Argument(help="File or folder to move.")],
    dst: Annotated[
        str,
        typer.Argument(help="New path, or folder to move into."),
    ],
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help=(
                "Move even if a stage writes it; its code must be changed by "
                "hand."
            ),
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            "--dry",
            help="Show what would change without changing anything.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
) -> None:
    """Move or rename a file or folder, updating what refers to it.

    It's moved with Git or DVC if either tracks it, and its paths are
    updated in calkit.yaml, e.g., stages' scripts, inputs, and outputs,
    figures, publications, and the showcase, and in the LaTeX documents
    stages build, e.g., in `\\ckfigure` and `\\includegraphics`.
    Moving a document's source also moves the PDF it's built into.

    `path` can be left out, e.g., `calkit mv old.csv new.csv`.
    A subproject is renamed by moving its folder, which also changes its name
    if it's named after the folder. What a project and its subprojects refer
    to is updated in all of them.

    A stage's code writes its outputs, so moving one takes `--force`, and
    changing the code to write it where it's moved.
    """
    import git as gitpython
    from pydantic import ValidationError

    import calkit.dvc
    import calkit.dvc.zip
    import calkit.git
    import calkit.latex
    import calkit.overleaf
    import calkit.provenance
    from calkit.models import ProjectInfo
    from calkit.models.pipeline import (
        LatexStage,
        WordToPdfStage,
        compile_output_template,
    )

    def get_built_path(stage: Any, project_folder: str) -> str | None:
        """Where Calkit builds a stage's document into a PDF, if it does."""
        if not isinstance(stage, dict):
            return None
        try:
            if stage.get("kind") == "latex":
                path = LatexStage.model_validate(dict(stage)).pdf_path
            elif stage.get("kind") == "word-to-pdf":
                path = WordToPdfStage.model_validate(dict(stage)).out_path
            else:
                return None
        except Exception:
            return None
        return posixpath.normpath(
            posixpath.join(project_folder, stage.get("wdir") or "", path)
        )

    def get_tracker(path: str) -> str | None:
        """What tracks a path: DVC with its own .dvc file, or Git."""
        if os.path.isfile(path + ".dvc"):
            return "DVC"
        if os.path.lexists(path) and repo.git.ls_files(
            "--", _get_pathspec(path)
        ):
            return "Git"
        return None

    def is_there(path: str) -> bool:
        return os.path.lexists(path) or os.path.isfile(path + ".dvc")

    def get_new_path(path: str) -> str:
        for move_src, move_dst in moves:
            moved = calkit.get_moved_path(path, move_src, move_dst)
            if moved is not None:
                return moved
        return path

    def text_mentions(text: str, names: list[str]) -> bool:
        return any(
            re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", text)
            for name in names
        )

    def mentions(path: str, names: list[str]) -> bool:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            return False
        return text_mentions(text, names)

    def is_ignored(path: str) -> bool:
        try:
            repo.git.check_ignore("-q", "--", os.path.abspath(path))
        except gitpython.GitCommandError:
            return False
        return True

    def append_ignore_entries(entries: list[str]) -> None:
        text = ""
        if os.path.isfile(".gitignore"):
            with open(".gitignore", encoding="utf-8") as f:
                text = f.read()
        if text and not text.endswith("\n"):
            text += "\n"
        calkit.write_text(".gitignore", text + "\n".join(entries) + "\n")

    def move_ignore_entries(move_src: str, move_dst: str) -> list[str]:
        """Point .gitignore entries for a path at where it's moved, e.g.,
        the ones DVC writes for an output, returning the files changed."""
        changed = []
        to_root = []
        folder = posixpath.dirname(move_src)
        while True:
            ignore_path = posixpath.join(folder, ".gitignore")
            lines = []
            if os.path.isfile(ignore_path):
                with open(ignore_path, encoding="utf-8") as f:
                    lines = f.read().split("\n")
            new_lines = []
            for line in lines:
                entry = line.strip().strip("/")
                moved = None
                # One without a slash is of that name at any depth, so isn't
                # only for this path
                if "/" in line.strip()[: len(entry)] and not re.search(
                    r"^[#!]|[*?\[]", entry
                ):
                    moved = calkit.get_moved_path(
                        posixpath.join(folder, entry), move_src, move_dst
                    )
                if moved is None:
                    new_lines.append(line)
                elif not folder or moved.startswith(folder + "/"):
                    new = posixpath.relpath(moved, folder) if folder else moved
                    new_lines.append(line.replace(entry, new, 1))
                else:
                    to_root.append("/" + moved)
            if new_lines != lines:
                calkit.write_text(ignore_path, "\n".join(new_lines))
                changed.append(ignore_path)
            if not folder:
                break
            folder = posixpath.dirname(folder)
        if to_root:
            append_ignore_entries(to_root)
            changed.append(".gitignore")
        return list(dict.fromkeys(changed))

    def find_mentions(is_folder: bool) -> list[str]:
        """Where files Git tracks mention what moved, as 'path:line', other
        than what's written by Calkit, updated, or pointed out already."""
        # A folder at the top is often just a word, e.g., 'data', so has to
        # look like a path
        end = r"(?![\w-]|\.\w)"
        if "/" not in src_path and is_folder:
            end = r"(?=/)"
        pattern = re.compile(rf"(?<![\w.-]){re.escape(src_path)}{end}")
        try:
            lines = repo.git.grep(
                "-nIzF",
                "-e",
                src_path,
                "--",
                _get_pathspec("."),
                *mention_excludes,
            ).split("\n")
        except gitpython.GitCommandError:
            # Exits with an error when there are none
            return []
        found = []
        for line in lines:
            path, _, rest = line.partition("\0")
            # From the top of the repo, where the project may not be
            path = Path(
                os.path.relpath(os.path.join(str(repo.working_tree_dir), path))
            ).as_posix()
            number, _, text = rest.partition("\0")
            if path in pointed_out or not pattern.search(text):
                continue
            # A dry run finds what would be updated too
            if dry_run and any(old in text for old in updated.get(path, [])):
                continue
            if path.endswith("calkit.yaml") and any(
                line in text for line in hinted_lines
            ):
                continue
            found.append(f"{path}:{number}")
        return found

    def get_disk_path(path: str) -> str:
        """A path with names as they are on disk, since a file system that
        ignores case finds them written another way, but Git doesn't."""
        parts: list[str] = []
        for part in path.split("/"):
            folder = "/".join(parts) or "."
            if os.path.lexists(posixpath.join(folder, part)):
                names = os.listdir(folder)
                if part not in names:
                    part = next(
                        (n for n in names if n.lower() == part.lower()), part
                    )
            parts.append(part)
        return "/".join(parts)

    def get_problem(info: dict, folder: str) -> str | None:
        """What's wrong with a project's info, if anything."""
        with calkit.in_project(folder or "."):
            try:
                ProjectInfo.model_validate(info)
            except ValidationError as e:
                error = e.errors()[0]
                where = ".".join(str(p) for p in error["loc"])
                return f"{where}: {error['msg']}"
        return None

    # What Calkit writes, which is updated when it's next written
    mention_excludes = [
        ":(exclude,glob)**/dvc.yaml",
        ":(exclude,glob)**/dvc.lock",
        ":(exclude,glob)**/.calkit/**",
    ]
    # Paths relative to the top project, resolving only the folder they're
    # in, since a link is moved as itself. Its subprojects can refer to each
    # other's files, and it to theirs, so all of them are updated.
    project_dir = calkit.find_project_dir()
    while (superproject_dir := calkit.get_superproject_dir(project_dir)) and (
        superproject_dir != project_dir
    ):
        project_dir = superproject_dir
    src_path, dst_path = [
        Path(
            os.path.relpath(
                os.path.join(
                    os.path.realpath(os.path.dirname(os.path.abspath(p))),
                    os.path.basename(os.path.abspath(p)),
                ),
                project_dir,
            )
        ).as_posix()
        for p in (src, dst)
    ]
    start_dir = Path.cwd().resolve()
    with calkit.in_project(project_dir):
        repo = _get_repo(commit=not (dry_run or no_commit))
        for path in (src_path, dst_path):
            if path == "." or path.startswith("../"):
                raise_error(f"{path} isn't in the project")
        src_path = get_disk_path(src_path)
        dst_path = posixpath.join(
            get_disk_path(posixpath.dirname(dst_path) or "."),
            posixpath.basename(dst_path),
        ).removeprefix("./")
        # Only the case of the name changing, on a file system that ignores
        # it, is the same file under both names, unlike two links to a file
        same_file = (
            src_path.lower() == dst_path.lower()
            and os.path.lexists(src_path)
            and os.path.lexists(dst_path)
            and os.path.samestat(os.lstat(src_path), os.lstat(dst_path))
        )
        if os.path.isdir(dst_path) and not same_file:
            # Where a link to a folder leads, since Git can't track what's
            # beyond one
            dst_path = Path(
                os.path.relpath(
                    os.path.realpath(dst_path), os.path.realpath(".")
                )
            ).as_posix()
            if dst_path.startswith("../"):
                raise_error(f"{dst} isn't in the project")
            dst_path = posixpath.join(
                "" if dst_path == "." else get_disk_path(dst_path),
                posixpath.basename(src_path),
            )
            same_file = False
        elif dst.endswith(("/", os.sep)) and not os.path.isdir(src_path):
            raise_error(f"{dst} isn't a folder")
        if src_path.endswith(".dvc") and os.path.isfile(src_path):
            raise_error(
                f"{src_path} is how DVC tracks "
                f"{src_path.removesuffix('.dvc')}; move that instead"
            )
        # Each project by its folder, before the move, leaving out those that
        # are repos of their own, e.g., Git submodules
        old_infos = {
            "" if wdir == "." else Path(wdir).as_posix(): info
            for wdir, info in calkit.iter_projects()
            if wdir == "." or not os.path.exists(os.path.join(wdir, ".git"))
        }
        for folder in old_infos:
            path = posixpath.relpath(src_path, folder or ".")
            if path.split("/")[0] in (
                "calkit.yaml",
                "dvc.yaml",
                "dvc.lock",
                ".calkit",
                ".dvc",
                ".git",
            ):
                raise_error(f"{src_path} is Calkit's and can't be moved")
        for path in (src_path, dst_path):
            folder = posixpath.dirname(path)
            while folder:
                if os.path.exists(posixpath.join(folder, ".git")):
                    raise_error(
                        f"{folder} is a Git repo of its own, so {path} has "
                        "to be moved from there"
                    )
                folder = posixpath.dirname(folder)
        if dst_path == src_path:
            raise_error(f"{src_path} is already there")
        if dst_path.startswith(src_path + "/"):
            raise_error(f"Can't move {src_path} into itself")
        # Windows won't move a folder a program is running in
        if sys.platform == "win32" and Path(src_path).resolve() in [
            start_dir,
            *start_dir.parents,
        ]:
            raise_error(f"Leave {src_path} before moving it")
        if (os.path.lexists(dst_path) and not same_file) or os.path.isfile(
            dst_path + ".dvc"
        ):
            raise_error(f"{dst_path} already exists")
        folder = posixpath.dirname(dst_path)
        while folder:
            if os.path.isfile(folder + ".dvc") and get_tracker(src_path):
                raise_error(
                    f"{folder} is stored with DVC as a whole, so can't take "
                    f"{src_path}, which {get_tracker(src_path)} tracks"
                )
            folder = posixpath.dirname(folder)
        for folder in old_infos:
            # One in a project that moves is still where it was in it
            if calkit.get_moved_path(folder, src_path, dst_path) is not None:
                continue
            for zip_path in calkit.dvc.zip.get_zip_path_map(folder or None):
                zip_path = posixpath.join(folder, zip_path)
                if calkit.get_moved_path(
                    zip_path, src_path, dst_path
                ) is not None or src_path.startswith(zip_path + "/"):
                    raise_error(
                        f"{zip_path} is stored as a zip with DVC, which "
                        "can't be moved yet"
                    )
        ck_infos = {
            folder: calkit.load_calkit_info(wdir=folder or None)
            for folder in old_infos
        }
        moves = [(src_path, dst_path)]
        new_folders = {folder: get_new_path(folder) for folder in old_infos}
        references = {
            folder: calkit.move_path_references(
                info, src_path, dst_path, project=(folder, new_folders[folder])
            )
            for folder, info in ck_infos.items()
        }
        # A subproject named after its folder still is, unless it's a project
        # of its own on a hub too, where its name is in its URL
        old_name, new_name = [posixpath.basename(p) for p in moves[0]]
        if (
            src_path in ck_infos
            and old_name != new_name
            and ck_infos[src_path].get("name") == old_name
            and not {"hub", "owner"} & set(ck_infos[src_path])
        ):
            ck_infos[src_path]["name"] = new_name
            references[src_path].append(
                calkit.MovedReference("name", old_name, new_name)
            )
        if not os.path.lexists(src_path) and get_tracker(src_path) is None:
            if not any(references.values()):
                raise_error(f"{src_path} doesn't exist")
        # What stages write has to move in their code too, except what Calkit
        # writes itself, e.g., an exported figure or a built PDF, which moves
        # with the document it's built from
        export_kinds = {
            "inkscape-export",
            "gimp-export",
            "pptx-export",
            "mermaid-export",
            "google-slides-export",
            "google-drawings-export",
            "google-docs-export",
            "google-sheets-export",
        }
        # Every project's stages, as its folder, how to name each in a
        # message, and the stage, before and after
        all_stages: list[tuple[str, str, dict, dict]] = []
        for folder, old_info in old_infos.items():
            old_stages = (old_info.get("pipeline") or {}).get("stages") or {}
            new_stages = (ck_infos[folder].get("pipeline") or {}).get(
                "stages"
            ) or {}
            all_stages += [
                (
                    folder,
                    calkit.qualify_with_project(folder, name),
                    stage,
                    new_stages.get(name) or {},
                )
                for name, stage in old_stages.items()
                if isinstance(stage, dict)
            ]
        written = []
        for folder, name, stage, new_stage in all_stages:
            # A project that moves as a whole still writes the same files
            if calkit.get_moved_path(folder, src_path, dst_path) is not None:
                continue
            built = get_built_path(stage, folder)
            new_built = get_built_path(new_stage, new_folders[folder])
            if built is not None and new_built is not None:
                moved_built = calkit.get_moved_path(built, src_path, dst_path)
                if moved_built is None and new_built != built:
                    if (
                        built.lower() != new_built.lower()
                        and is_there(built)
                        and is_there(new_built)
                    ):
                        raise_error(
                            f"{new_built} already exists, which is where "
                            f"stage '{name}' would build it now"
                        )
                    if (built, new_built) not in moves:
                        moves.append((built, new_built))
                elif moved_built is not None and moved_built != new_built:
                    source = stage.get("target_path") or stage.get(
                        "word_doc_path"
                    )
                    raise_error(
                        f"Stage '{name}' builds {built} from {source}; "
                        "move that instead"
                    )
            if stage.get("kind") in export_kinds:
                continue
            wdir = posixpath.join(folder, stage.get("wdir") or "")
            for out in stage.get("outputs") or []:
                out_path = out.get("path") if isinstance(out, dict) else out
                if not isinstance(out_path, str):
                    continue
                out_path = posixpath.normpath(posixpath.join(wdir, out_path))
                if out_path == built:
                    continue
                if (
                    calkit.get_moved_path(out_path, src_path, dst_path)
                    or src_path.startswith(out_path.rstrip("/") + "/")
                    or (
                        "{" in out_path
                        and compile_output_template(out_path).match(src_path)
                    )
                ):
                    written.append((name, out_path))
        if written and not force:
            raise_error(
                "Stages write these, so their code must change too; use "
                "--force, then edit it:\n"
                + "\n".join(
                    f"- {out_path} by stage '{name}'"
                    for name, out_path in written
                )
            )
        # A built PDF is referred to by its own path, e.g., a publication's
        for move_src, move_dst in moves[1:]:
            for folder, info in ck_infos.items():
                references[folder] += calkit.move_path_references(
                    info,
                    move_src,
                    move_dst,
                    project=(new_folders[folder], new_folders[folder]),
                )
        # What can't be used where it's moved, e.g., a script outside the
        # folder its stage runs in
        for folder, info in ck_infos.items():
            if not references[folder]:
                continue
            problem = get_problem(info, folder)
            if problem and not get_problem(old_infos[folder], folder):
                path = posixpath.join(folder, "calkit.yaml")
                raise_error(f"{path} wouldn't be valid: {problem}")
        # What Calkit records by path, e.g., where a file was imported from
        new_records: dict[str, dict] = {}
        for folder, new_folder in new_folders.items():
            for record_path in (
                calkit.overleaf.get_sync_info_fpath(),
                calkit.provenance.IMPORT_LOCK_FPATH,
            ):
                old_record_path = os.path.join(folder, record_path)
                if not os.path.isfile(old_record_path):
                    continue
                try:
                    with open(old_record_path, encoding="utf-8") as f:
                        records = json.load(f)
                except ValueError as e:
                    raise_error(f"{old_record_path} isn't valid JSON: {e}")
                if not isinstance(records, dict):
                    continue
                moved_records = {
                    posixpath.relpath(
                        get_new_path(
                            posixpath.normpath(posixpath.join(folder, k))
                        ),
                        new_folder or ".",
                    ): v
                    for k, v in records.items()
                }
                if list(moved_records) != [
                    posixpath.normpath(k) for k in records
                ]:
                    new_records[os.path.join(new_folder, record_path)] = (
                        moved_records
                    )
        # Paths in the LaTeX documents stages build, which are found from
        # where they are now, and saved where they're moved
        doc_edits: dict[str, tuple[str, list[tuple[str, str]]]] = {}
        hints = []
        for folder, new_folder in new_folders.items():
            config_path = posixpath.join(folder, ".dvc", "config")
            if posixpath.dirname(folder) == posixpath.dirname(
                new_folder
            ) or not os.path.isfile(config_path):
                continue
            with open(config_path, encoding="utf-8") as f:
                urls = re.findall(
                    r"(?m)^\s*url\s*=\s*(\.\./\.\./.*)$", f.read()
                )
            hints += [
                f"{posixpath.join(new_folder, '.dvc', 'config')} has a remote "
                f"at {url}, relative to where it was; change it"
                for url in urls
            ]
        for folder, name, stage, _ in all_stages:
            if stage.get("kind") != "latex":
                continue
            target_path = posixpath.normpath(
                posixpath.join(
                    stage.get("wdir") or "", str(stage.get("target_path"))
                )
            )
            target = posixpath.join(folder, target_path)
            new_target = get_new_path(target)
            sources = [target] + [
                posixpath.normpath(posixpath.join(folder, p))
                for p in calkit.latex.detect_inputs(
                    target_path, wdir=folder or None
                )
                if p.endswith(".tex")
            ]
            texts = {}
            for source in sources:
                try:
                    with open(source, encoding="utf-8") as f:
                        texts[source] = f.read()
                except UnicodeDecodeError:
                    hints.append(
                        f"{get_new_path(source)} isn't UTF-8, so its paths "
                        "weren't updated; check them"
                    )
                except OSError:
                    continue
            graphics_dirs = [
                folder_name
                for text in texts.values()
                for folder_name in calkit.latex.get_graphics_dirs(text)
            ]
            for source, text in texts.items():
                if source in doc_edits:
                    continue
                if re.search(
                    r"\\(sub)?(import|includefrom|inputfrom)\b", text
                ):
                    hints.append(
                        f"{get_new_path(source)} uses the import package, "
                        "whose paths aren't updated; check them"
                    )
                dirs = list(
                    dict.fromkeys(
                        [
                            (
                                posixpath.dirname(target),
                                posixpath.dirname(new_target),
                            ),
                            (
                                posixpath.dirname(source),
                                posixpath.dirname(get_new_path(source)),
                            ),
                        ]
                    )
                )
                # All at once, since an include that didn't move is
                # pointed at from where it's looked for now
                unresolved: list[str] = []
                text, changes = calkit.latex.move_references(
                    text,
                    src_path,
                    dst_path,
                    dirs,
                    exists=lambda p: (
                        os.path.exists(p) or os.path.isfile(p + ".dvc")
                    ),
                    also=moves[1:],
                    unresolved=unresolved,
                    project=(folder, new_folders[folder]),
                    graphics_dirs=graphics_dirs,
                )
                if changes:
                    doc_edits[source] = (text, changes)
                if unresolved:
                    hints.append(
                        f"{get_new_path(source)} is looked for from another "
                        "folder now, where TeX may not find "
                        + ", ".join(dict.fromkeys(unresolved))
                        + "; check the paths it includes"
                    )
        # What can't be updated safely is pointed out instead, e.g., a
        # script reading the path
        pointed_out: set[str] = set()
        hinted_lines: set[str] = set()
        for folder, name, stage, new_stage in all_stages:
            wdir = posixpath.normpath(
                posixpath.join(folder, stage.get("wdir") or "")
            )
            new_wdir = posixpath.normpath(
                posixpath.join(
                    new_folders[folder], new_stage.get("wdir") or ""
                )
            )
            # What moves along with where it runs is where it was from there
            names = [src_path]
            moves_along = (
                calkit.get_moved_path(wdir, src_path, dst_path) is not None
            )
            if not moves_along:
                names.append(posixpath.relpath(src_path, wdir))
            names = list(dict.fromkeys(names))
            command = stage.get("command")
            if isinstance(command, str):
                hints += [
                    f"Stage '{name}' has {n} in its command; change it if it "
                    "refers to what moved"
                    for n in names
                    if text_mentions(command, [n])
                ][-1:]
                hinted_lines |= {
                    line.strip()
                    for line in command.splitlines()
                    if text_mentions(line, names)
                }
            # Its paths in calkit.yaml are rebased, but not those its
            # command and code use
            code = [str(command or "")] + [
                str(a) for a in stage.get("args") or []
            ]
            for key in ("script_path", "notebook_path"):
                with contextlib.suppress(OSError):
                    code.append(
                        Path(wdir, str(stage.get(key))).read_text(
                            encoding="utf-8", errors="replace"
                        )
                    )
            if posixpath.dirname(new_wdir) != posixpath.dirname(wdir) and any(
                ".." in text for text in code
            ):
                new_name = calkit.qualify_with_project(
                    new_folders[folder], name.rpartition(":")[2]
                )
                hints.append(
                    f"Stage '{new_name}' runs in {new_wdir} now, so check the "
                    "paths outside it that its command and code use"
                )
            new_args = new_stage.get("args") or []
            for arg, new_arg in zip(stage.get("args") or [], new_args):
                if arg == new_arg and isinstance(arg, str):
                    arg_path = posixpath.normpath(posixpath.join(wdir, arg))
                    # Whole, or as part of it, e.g., --input=data/raw.csv
                    if (
                        not moves_along
                        and calkit.get_moved_path(arg_path, src_path, dst_path)
                    ) or text_mentions(arg, names):
                        hints.append(
                            f"Stage '{name}' has {arg} in its args; change "
                            "it if it refers to what moved"
                        )
            for key in ("script_path", "notebook_path", "target_path"):
                file_path = stage.get(key)
                if (
                    not isinstance(file_path, str)
                    or stage.get("kind") == "latex"
                ):
                    continue
                file_path = posixpath.normpath(posixpath.join(wdir, file_path))
                file_dir = posixpath.dirname(file_path) or "."
                file_names = list(names)
                if calkit.get_moved_path(file_dir, src_path, dst_path) is None:
                    file_names.append(posixpath.relpath(src_path, file_dir))
                if mentions(file_path, file_names):
                    hints.append(
                        f"{get_new_path(file_path)} mentions {src_path}; "
                        "change it if it refers to what moved"
                    )
                    pointed_out |= {file_path, get_new_path(file_path)}
        for name, out_path in written:
            hints.append(
                f"Change stage '{name}' to write {get_new_path(out_path)}"
            )
        # Say what will change, or did
        verb = "Would move" if dry_run else "Moved"
        for move_src, move_dst in moves:
            tracker = get_tracker(move_src)
            how = f" with {tracker}" if tracker else ""
            if not os.path.lexists(move_src) and tracker is None:
                how = " (only where it's referred to, since it doesn't exist)"
            typer.echo(f"{verb} {move_src} to {move_dst}{how}")
            if move_src != src_path and os.path.lexists(move_dst):
                hints.append(f"{move_dst} already exists, so wasn't replaced")
        for folder, refs in references.items():
            if not refs:
                continue
            verb = "Would update" if dry_run else "Updated"
            path = posixpath.join(new_folders[folder], "calkit.yaml")
            typer.echo(f"{verb} {path}:")
            for ref in refs:
                typer.echo(f"  {ref.location}: {ref.old} -> {ref.new}")
        for source, (_, changes) in doc_edits.items():
            verb = "Would update" if dry_run else "Updated"
            typer.echo(f"{verb} {get_new_path(source)}:")
            for old, new in changes:
                typer.echo(f"  {old} -> {new}")
        committed = True
        if not dry_run:
            # What changes, to commit
            changed_paths = []
            new_paths = []
            gitmodules = ""
            if os.path.isfile(".gitmodules"):
                gitmodules = Path(".gitmodules").read_text(encoding="utf-8")
            # Move the files, then what refers to them
            for move_src, move_dst in moves:
                tracker = get_tracker(move_src)
                ignored = tracker is None and is_ignored(move_src)
                exists = os.path.lexists(move_src)
                if (not exists and tracker is None) or (
                    move_src != src_path and os.path.lexists(move_dst)
                ):
                    continue
                if posixpath.dirname(move_dst):
                    os.makedirs(posixpath.dirname(move_dst), exist_ok=True)
                if tracker == "DVC":
                    # A subproject can have a DVC repo of its own
                    dvc_repo = calkit.dvc.get_dvc_repo(
                        posixpath.dirname(move_src) or None
                    )
                    # Without its advice on what to add to Git
                    with dvc_repo.scm_context(quiet=True):
                        dvc_repo.move(move_src, move_dst)
                    # DVC changes the .gitignore files beside them too
                    for path in (move_src, move_dst):
                        new_paths.append(
                            posixpath.join(
                                posixpath.dirname(path), ".gitignore"
                            )
                        )
                    # Git may not have had the old one
                    for path in (move_src, move_dst):
                        with contextlib.suppress(gitpython.GitCommandError):
                            repo.git.add(
                                "--all", "--", _get_pathspec(path + ".dvc")
                            )
                elif tracker == "Git" and move_src.lower() == move_dst.lower():
                    # Git can't change only the case of a name on a file
                    # system that ignores it, so goes through another one
                    tmp_path = os.path.abspath(move_dst + ".calkit-mv")
                    repo.git.mv(os.path.abspath(move_src), tmp_path)
                    repo.git.mv(tmp_path, os.path.abspath(move_dst))
                elif tracker == "Git":
                    repo.git.mv(
                        os.path.abspath(move_src), os.path.abspath(move_dst)
                    )
                else:
                    shutil.move(move_src, move_dst)
                if tracker is not None:
                    changed_paths += [move_src, move_dst]
                    changed_paths += [move_src + ".dvc", move_dst + ".dvc"]
                # DVC keeps its own entries for what it tracks with a .dvc
                # file
                if tracker != "DVC":
                    for ignore_path in move_ignore_entries(move_src, move_dst):
                        typer.echo(f"Updated {ignore_path}")
                        new_paths.append(ignore_path)
                # E.g., if it was ignored by its name
                if ignored and not is_ignored(move_dst):
                    append_ignore_entries(["/" + move_dst])
                    typer.echo("Updated .gitignore")
                    new_paths.append(".gitignore")
                # A file in a folder DVC tracks as a whole changes the folder
                for path in (move_src, move_dst):
                    folder = posixpath.dirname(path)
                    while folder:
                        if os.path.isfile(folder + ".dvc"):
                            hints.append(
                                f"{folder} is stored with DVC as a whole, so "
                                f"run 'calkit add {folder}' to save it"
                            )
                        folder = posixpath.dirname(folder)
            # Git keeps submodules' folders in there
            if gitmodules and gitmodules != Path(".gitmodules").read_text(
                encoding="utf-8"
            ):
                changed_paths.append(".gitmodules")
            for folder, refs in references.items():
                new_folder = new_folders[folder]
                if refs:
                    calkit.save_calkit_info(
                        ck_infos[folder], wdir=new_folder or None
                    )
                    changed_paths.append(
                        posixpath.join(new_folder, "calkit.yaml")
                    )
            for record_path, records in new_records.items():
                with open(record_path, "w", encoding="utf-8") as f:
                    json.dump(records, f, indent=2)
                changed_paths.append(record_path)
            for source, (text, _) in doc_edits.items():
                calkit.write_text(get_new_path(source), text)
                changed_paths.append(get_new_path(source))
            if any(
                ref.location.startswith(("pipeline.", "subprojects"))
                for refs in references.values()
                for ref in refs
            ):
                # Only those compiled before, so none is left to commit
                for folder in new_folders.values():
                    dvc_yaml_path = posixpath.join(folder, "dvc.yaml")
                    if os.path.isfile(dvc_yaml_path):
                        with calkit.in_project(folder or "."):
                            _compile_pipeline(calkit.load_calkit_info())
                        changed_paths.append(dvc_yaml_path)
            if not no_commit:
                committed = _commit_paths(
                    repo,
                    changed_paths,
                    f"Move {src_path} to {dst_path}",
                    new_paths=new_paths,
                )
        for hint in dict.fromkeys(hints):
            warn(hint)
        # Mentions elsewhere, e.g., in docs and code comments
        updated = {
            posixpath.join(folder, "calkit.yaml"): [ref.old for ref in refs]
            for folder, refs in references.items()
        } | {
            source: [old for old, _ in changes]
            for source, (_, changes) in doc_edits.items()
        }
        mentioned = find_mentions(
            os.path.isdir(src_path if dry_run else dst_path)
        )
        if mentioned:
            n_shown = 20
            shown = mentioned[:n_shown]
            if len(mentioned) > n_shown:
                shown.append(f"and {len(mentioned) - n_shown} more")
            warn(
                f"{src_path} is mentioned in these too; change them if they "
                "refer to what moved:\n" + "\n".join(f"- {m}" for m in shown)
            )
        if (
            any(
                ref.location.startswith("pipeline.")
                for refs in references.values()
                for ref in refs
            )
            and not dry_run
        ):
            typer.echo(
                "Stages that use it will rerun the next time the pipeline runs"
            )
        if not committed:
            raise typer.Exit(1)


@rename_app.command(name="subproject")
def rename_subproject(
    old: Annotated[str, typer.Argument(help="Folder of the subproject.")],
    new: Annotated[str, typer.Argument(help="New folder.")],
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            "--dry",
            help="Show what would change without changing anything.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
) -> None:
    """Rename a subproject by moving its folder, updating what refers to it.

    This is the same as `calkit rename path`, after checking that it's a
    subproject.
    """
    if (
        not os.path.isfile(os.path.join(old, "calkit.yaml"))
        or calkit.get_superproject_dir(old) is None
    ):
        raise_error(f"{old} isn't a subproject")
    rename_path(old, new, force=False, dry_run=dry_run, no_commit=no_commit)


@rename_app.command(name="stage")
def rename_stage(
    old: Annotated[
        str,
        typer.Argument(
            help="Name of the stage.", autocompletion=complete_stage_names
        ),
    ],
    new: Annotated[str, typer.Argument(help="New name.")],
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            "--dry",
            help="Show what would change without changing anything.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
) -> None:
    """Rename a pipeline stage, updating what refers to it.

    Its runs are renamed in dvc.lock and .calkit/stage-runs.json too, along
    with the files Calkit keeps for it, e.g., its scheduler logs, so it
    isn't rerun.
    """
    import hashlib

    import calkit.git
    import calkit.markdown
    import calkit.pipeline

    def get_file_stem(name: str) -> str:
        # As the stage's model names its files
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
        if safe != name:
            safe += "-" + hashlib.md5(name.encode()).hexdigest()[:8]
        return safe

    def get_new_name(name: str) -> str:
        """A stage's name in DVC after the rename, e.g., an item's, or a
        stage generated from it, e.g., a document's diff."""
        if name == old:
            return new
        # An item is named like 'old@1', or 'old[1]' if its inputs are
        # detected
        for sep in ("@", "/", "["):
            if name.startswith(old + sep):
                return new + name[len(old) :]
        if name.startswith(old + "-diff-") and name not in stages:
            return new + name[len(old) :]
        return name

    def edit_cmd(cmd: str) -> str:
        if cmd in new_cmds:
            return new_cmds[cmd]
        # A scheduler's job is named after it, where Calkit's command names
        # it, not where a command of the user's own has a --name
        cmd = SCHEDULER_NAME_RE.sub(
            lambda m: m.group("start") + get_new_name(m.group("name")), cmd
        )
        cmd = DETECT_INPUTS_NAME_RE.sub(
            lambda m: m.group("start") + get_new_name(m.group("name")), cmd
        )
        for src, dst in path_moves:
            cmd = _replace_path(cmd, src, dst)
        return cmd

    def edit_path(path: str) -> str:
        for src, dst in path_moves:
            path = _replace_path(path, src, dst)
        return path

    def walk(node: Any, location: str) -> None:
        # What's made by it, e.g., a figure, or a notebook or app
        if isinstance(node, list):
            for i, item in enumerate(node):
                walk(item, f"{location}[{i}]")
        elif isinstance(node, dict):
            for key, value in node.items():
                loc = f"{location}.{key}" if location else str(key)
                if key == "stage" and isinstance(value, str):
                    new_value = get_new_name(value)
                    if new_value != value:
                        node[key] = new_value
                        references.append((loc, value, new_value))
                else:
                    walk(value, loc)

    project_dir, old = _split_project_name(calkit.find_project_dir(), old)
    new = _split_project_name(calkit.find_project_dir(), new)[1]
    with calkit.in_project(project_dir):
        repo = _get_repo(commit=not (dry_run or no_commit))
        ck_info = calkit.load_calkit_info()
        old_info = calkit.load_calkit_info(read_only=True)
        stages = (ck_info.get("pipeline") or {}).get("stages") or {}
        if old not in stages:
            raise_error(f"Stage '{old}' doesn't exist")
        if new == old:
            raise_error(f"Stage '{old}' is already named that")
        if not calkit.pipeline.STAGE_NAME_RE.fullmatch(new):
            raise_error(
                f"'{new}' can't be a stage's name; use letters, numbers, "
                "dots, dashes, or underscores, starting with a letter or "
                "number"
            )
        dvc_stages: dict = {}
        if os.path.isfile("dvc.yaml"):
            with open("dvc.yaml", encoding="utf-8") as f:
                dvc_stages = (calkit.ryaml.load(f) or {}).get("stages") or {}
        if new in stages or new in dvc_stages:
            raise_error(f"Stage '{new}' already exists")
        # The stages it stands for in DVC, e.g., those a Markdown file
        # declares, named 'old/sub', each keeping files by its own name
        dvc_names = [old] + list(dvc_stages)
        recorded_paths: list[str] = []
        if os.path.isfile("dvc.lock"):
            with open("dvc.lock", encoding="utf-8") as f:
                locked = (calkit.ryaml.load(f) or {}).get("stages") or {}
            dvc_names += list(locked)
            recorded_paths = [
                str(item.get("path"))
                for entry in locked.values()
                for item in entry.get("outs") or []
            ]
        dvc_names += list(calkit.read_stage_runs())
        stage = stages[old]
        if isinstance(stage, dict) and stage.get("kind") == "markdown":
            with contextlib.suppress(Exception):
                dvc_names += calkit.markdown.get_stage_names(
                    str(stage.get("target_path")),
                    old,
                    pdf=bool(stage.get("pdf")),
                )
        renamed = {
            name: get_new_name(name)
            for name in dict.fromkeys(n.split("@")[0] for n in dvc_names)
            if get_new_name(name) != name
        }
        # The files Calkit keeps for each, by its name, its own first, so a
        # folder of them, e.g., its date ranges, moves as a whole
        path_moves: list[tuple[str, str]] = []
        for name, new_name in renamed.items():
            old_stem, new_stem = get_file_stem(name), get_file_stem(new_name)
            path_moves += [
                (
                    f".calkit/{folder}/{old_stem}{ext}",
                    f".calkit/{folder}/{new_stem}{ext}",
                )
                for folder, ext in [
                    ("stage-commands", ".sh"),
                    ("stage-setup", ".json"),
                    ("env-vars", ".json"),
                ]
            ]
            path_moves += [
                (
                    f".calkit/{folder}/{name}{ext}",
                    f".calkit/{folder}/{new_name}{ext}",
                )
                for folder, ext in [
                    ("date-ranges", ""),
                    ("local/date-ranges", ""),
                    ("local/date-range-checks", ".json"),
                ]
            ]
        # Its detected inputs are kept in the folder it runs in
        wdir = stage.get("wdir") if isinstance(stage, dict) else None
        for folder in dict.fromkeys(["", wdir or ""]):
            detected_dir = posixpath.normpath(
                posixpath.join(folder, calkit.core.DETECTED_INPUTS_DIR)
            )
            path_moves += [
                (f"{detected_dir}/{old}{ext}", f"{detected_dir}/{new}{ext}")
                for ext in ("", ".json")
            ]
        # Its scheduler logs, e.g., 'old.out', 'old@1.out', or 'old/sub.out'
        # in a folder of its own
        # including any only recorded, e.g., one that's not on this machine
        log_dir = ".calkit/scheduler/logs"
        log_names = os.listdir(log_dir) if os.path.isdir(log_dir) else []
        log_names += [
            path.removeprefix(log_dir + "/").split("/")[0]
            for path in recorded_paths
            if path.startswith(log_dir + "/")
        ]
        for fname in sorted(set(log_names)):
            name = fname.removesuffix(".out").split("@")[0]
            if get_new_name(name) != name:
                path_moves.append(
                    (
                        f"{log_dir}/{fname}",
                        f"{log_dir}/{get_new_name(name)}{fname[len(name) :]}",
                    )
                )
        # Where calkit.yaml refers to it
        references: list[tuple[str, str, str]] = []
        _rename_key(stages, old, new)
        references.append(("pipeline.stages", old, new))
        stage = stages[new]
        if isinstance(stage, dict) and stage.get("name") == old:
            stage["name"] = new
            references.append((f"pipeline.stages.{new}.name", old, new))
        log_re = re.compile(
            rf"(?<=^{re.escape(log_dir)}/){re.escape(old)}(?=[@/]|\.out$)"
        )
        for name, s in stages.items():
            if not isinstance(s, dict):
                continue
            for key in ("inputs", "outputs"):
                items = s.get(key) or []
                for i, item in enumerate(items):
                    loc = f"pipeline.stages.{name}.{key}[{i}]"
                    if isinstance(item, dict):
                        # Or one of its items, e.g., 'old@1'
                        item_name = item.get("from_stage_outputs")
                        if isinstance(item_name, str) and (
                            get_new_name(item_name) != item_name
                        ):
                            item["from_stage_outputs"] = get_new_name(
                                item_name
                            )
                            references.append(
                                (
                                    f"{loc}.from_stage_outputs",
                                    item_name,
                                    item["from_stage_outputs"],
                                )
                            )
                        path = item.get("path")
                        if isinstance(path, str) and log_re.search(path):
                            item["path"] = log_re.sub(new, path)
                            references.append(
                                (f"{loc}.path", path, item["path"])
                            )
                    elif isinstance(item, str) and log_re.search(item):
                        items[i] = log_re.sub(new, item)
                        references.append((loc, item, items[i]))
            scheduler = s.get("scheduler")
            if not isinstance(scheduler, dict):
                continue
            log_path = scheduler.get("log_path")
            if isinstance(log_path, str) and log_re.search(log_path):
                scheduler["log_path"] = log_re.sub(new, log_path)
                references.append(
                    (
                        f"pipeline.stages.{name}.scheduler.log_path",
                        log_path,
                        scheduler["log_path"],
                    )
                )
        for key, value in ck_info.items():
            if key not in ("pipeline", "environments", "parameters"):
                walk(value, str(key))
        moved_inputs, hints = _move_input_paths(stages, path_moves)
        references += moved_inputs
        new_cmds = _get_new_cmds(old_info, ck_info, get_new_name)
        # Say what will change, or did, and do it
        verb = "Would update" if dry_run else "Updated"
        typer.echo(f"{verb} calkit.yaml:")
        for location, old_value, new_value in references:
            typer.echo(f"  {location}: {old_value} -> {new_value}")
        changed_paths = _move_paths(repo, path_moves, dry_run)
        changed_paths += _update_run_records(
            get_new_name, edit_cmd, edit_path, dry_run
        )
        for hint in hints:
            warn(hint)
        _warn_if_verified(ck_info)
        if dry_run:
            return
        calkit.save_calkit_info(ck_info)
        changed_paths.append("calkit.yaml")
        changed_paths += _compile_pipeline(ck_info)
        changed_paths += _update_superproject(project_dir)
        if not no_commit:
            if not _commit_paths(
                repo, changed_paths, f"Rename stage {old} to {new}"
            ):
                raise typer.Exit(1)


@rename_app.command(name="environment|env")
def rename_environment(
    old: Annotated[
        str,
        typer.Argument(
            help="Name of the environment.",
            autocompletion=complete_environment_names,
        ),
    ],
    new: Annotated[str, typer.Argument(help="New name.")],
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            "--dry",
            help="Show what would change without changing anything.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
) -> None:
    """Rename an environment, updating what refers to it.

    Stages using it are updated, including as part of another, e.g.,
    'cluster:main', as are other environments and notebooks.
    Its lock file is moved, and its stages' runs updated in dvc.lock and
    .calkit/stage-runs.json, so they aren't rerun, unless it's an option of
    a switch or they use its name for something else.
    """
    import copy

    import calkit.environments
    import calkit.environments.docker
    import calkit.git
    import calkit.markdown
    import calkit.pipeline

    def get_new_env(value: str) -> str:
        """An environment reference after the rename, e.g., 'cluster:main'
        for 'cluster:old'."""
        # Or one of a switch's options without a name, e.g., 'old.1'
        sep = calkit.environments.COMPOSITE_ENV_SEP
        return sep.join(
            new + p[len(old) :]
            if p == old or re.fullmatch(rf"{re.escape(old)}\.\d+", p)
            else p
            for p in value.split(sep)
        )

    def set_env(node: Any, key: Any, location: str) -> None:
        # One without it uses its default, e.g., a word-to-pdf stage
        if isinstance(node, dict) and key not in node:
            return
        value = node[key]
        if not isinstance(value, str):
            return
        new_value = get_new_env(value)
        if new_value != value:
            node[key] = new_value
            references.append((location, value, new_value))

    def get_new_name(name: str) -> str:
        return item_renames.get(name, name)

    def get_venv_prefixes() -> dict[str, str]:
        """Where each venv without a prefix of its own is by default."""
        others = {k: e for k, e in envs.items() if isinstance(e, dict)}
        return {
            name: calkit.environments.get_default_venv_prefix(
                others, str(e["path"]), name
            )
            for name, e in others.items()
            if e.get("kind") in ("venv", "uv-venv")
            and not e.get("prefix")
            and e.get("path")
        }

    def get_job_name(name: str, stage: dict, values: dict) -> str | None:
        """The name a scheduler gives an iterated stage's item's job, e.g.,
        'sim@py,1', as the stage's model writes it."""
        from dvc.parsing.interpolate import to_str

        arg_names: list = []
        for iteration in stage.get("iterate_over") or []:
            arg_name = (iteration or {}).get("arg_name")
            arg_names += arg_name if isinstance(arg_name, list) else [arg_name]
        if not all(isinstance(a, str) and a in values for a in arg_names):
            return None
        return f"{name}@" + ",".join(to_str(values[a]) for a in arg_names)

    def edit_cmd(cmd: str) -> str:
        if cmd in new_cmds:
            return new_cmds[cmd]
        # Where Calkit's commands name it to run something in it, and an
        # iterated stage's job named by it
        cmd = _edit_calkit_args(
            cmd,
            lambda part: ENV_FLAG_RE.sub(
                lambda m: (
                    m.group("passed")
                    or m.group("flag") + get_new_env(m.group("env"))
                ),
                part,
            ),
        )
        cmd = SCHEDULER_NAME_RE.sub(
            lambda m: (
                m.group("start")
                + job_renames.get(m.group("name"), m.group("name"))
            ),
            cmd,
        )
        for src, dst in path_moves:
            cmd = _replace_path(cmd, src, dst)
        return cmd

    def edit_path(path: str) -> str:
        for src, dst in path_moves:
            path = _replace_path(path, src, dst)
        return path

    def edit_run(run: dict) -> bool:
        # The environment it ran in, and what its switches picked
        before = copy.deepcopy(run.get("environment"))
        env = run.get("environment")
        if isinstance(env, str):
            run["environment"] = get_new_env(env)
        elif isinstance(env, dict):
            if isinstance(env.get("name"), str):
                env["name"] = get_new_env(env["name"])
            picks = env.get("switch")
            if isinstance(picks, str):
                env["switch"] = get_new_env(picks)
            elif isinstance(picks, dict):
                env["switch"] = {
                    get_new_env(k): get_new_env(v) if isinstance(v, str) else v
                    for k, v in picks.items()
                }
        return run.get("environment") != before

    project_dir, old = _split_project_name(calkit.find_project_dir(), old)
    new = _split_project_name(calkit.find_project_dir(), new)[1]
    with calkit.in_project(project_dir):
        repo = _get_repo(commit=not (dry_run or no_commit))
        ck_info = calkit.load_calkit_info()
        old_info = calkit.load_calkit_info(read_only=True)
        envs = ck_info.get("environments") or {}
        if not isinstance(envs, dict) or old not in envs:
            raise_error(f"Environment '{old}' doesn't exist")
        env = envs[old]
        source = calkit.markdown.env_source_path(env)
        if source is not None:
            raise_error(f"Environment '{old}' is declared in {source}")
        if new == old:
            raise_error(f"Environment '{old}' is already named that")
        if not calkit.pipeline.STAGE_NAME_RE.fullmatch(new):
            raise_error(
                f"'{new}' can't be an environment's name; use letters, "
                "numbers, dots, dashes, or underscores, starting with a "
                "letter or number"
            )
        if new in envs:
            raise_error(f"Environment '{new}' already exists")
        for name, e in envs.items():
            # A switch's options without names of their own are named
            # after it
            if (
                isinstance(e, dict)
                and e.get("kind") == calkit.environments.SWITCH_KIND
                and re.fullmatch(rf"{re.escape(name)}\.\d+", new)
            ):
                raise_error(f"Environment '{new}' already exists")
        references: list[tuple[str, str, str]] = []
        prefixes_before = get_venv_prefixes()
        _rename_key(envs, old, new)
        references.append(("environments", old, new))
        # What's built for it is named after it unless it says otherwise,
        # so it's kept rather than built again
        if isinstance(env, dict) and env.get("kind") == "docker":
            if not env.get("image") and env.get("path"):
                try:
                    image = calkit.environments.docker.get_image_name(old, env)
                except ValueError:
                    image = None
                if image is not None:
                    env["image"] = image
                    references.append((f"environments.{new}.image", "", image))
        # A venv's default prefix can be named after it, or depend on where
        # the others' are, e.g., two with specs in one folder, so any that
        # would move keeps where it is, until none would
        changed = True
        while changed:
            changed = False
            for name, prefix in get_venv_prefixes().items():
                before = prefixes_before.get(old if name == new else name)
                if before is not None and before != prefix:
                    envs[name]["prefix"] = before
                    references.append(
                        (f"environments.{name}.prefix", "", before)
                    )
                    changed = True
        # Other environments using it
        switches = []
        for name, e in envs.items():
            if not isinstance(e, dict):
                continue
            loc = f"environments.{name}"
            with_ = e.get("with")
            if isinstance(with_, str):
                set_env(e, "with", f"{loc}.with")
            elif isinstance(with_, list):
                for i in range(len(with_)):
                    set_env(with_, i, f"{loc}.with[{i}]")
            for i, option in enumerate(e.get("switch") or []):
                if isinstance(option, dict):
                    if option.get("use") == old:
                        switches.append(name)
                    set_env(option, "use", f"{loc}.switch[{i}].use")
            # One it defines in place is named after it
            if name == new and any(
                isinstance(option, dict)
                and isinstance(option.get("use"), dict)
                for option in e.get("switch") or []
            ):
                switches.append(name)
        # Stages using it, including an iterated stage's items, which can
        # be named after the environments they use
        hints = []
        params = ck_info.get("parameters")
        item_renames: dict[str, str] = {}
        job_renames: dict[str, str] = {}
        detected_moves: list[tuple[str, str]] = []
        stages = (ck_info.get("pipeline") or {}).get("stages") or {}
        for name, stage in stages.items():
            if not isinstance(stage, dict):
                continue
            loc = f"pipeline.stages.{name}"
            set_env(stage, "environment", f"{loc}.environment")
            for key in ("diff_filter", "pdf"):
                if isinstance(stage.get(key), dict):
                    set_env(
                        stage[key], "environment", f"{loc}.{key}.environment"
                    )
            env_field = stage.get("environment")
            if not isinstance(env_field, str) or "{" not in env_field:
                continue
            stage_before = copy.deepcopy(dict(stage))
            try:
                items_before = calkit.pipeline.get_iteration_items(
                    dict(stage), params
                )
            except Exception:
                items_before = {}
            n_references = len(references)
            for i, iteration in enumerate(stage.get("iterate_over") or []):
                if not isinstance(iteration, dict):
                    continue
                arg_name = iteration.get("arg_name")
                values = iteration.get("values")
                arg_names = (
                    arg_name if isinstance(arg_name, list) else [arg_name]
                )
                if not isinstance(values, list):
                    continue
                exclude = iteration.get("exclude")
                exclude = exclude if isinstance(exclude, list) else []
                for k, arg in enumerate(arg_names):
                    # A row's column, e.g., '{row.env}'
                    columns = re.findall(
                        r"\{" + re.escape(str(arg)) + r"\.(\w+)\}", env_field
                    )
                    for j, value in enumerate(values):
                        for column in columns:
                            if isinstance(value, dict):
                                set_env(
                                    value,
                                    column,
                                    f"{loc}.iterate_over[{i}].values[{j}]."
                                    f"{column}",
                                )
                    if (
                        not isinstance(arg, str)
                        or "{" + arg + "}" not in env_field
                    ):
                        continue
                    for j, value in enumerate(exclude):
                        exclude_loc = f"{loc}.iterate_over[{i}].exclude[{j}]"
                        if isinstance(value, dict):
                            set_env(value, arg, f"{exclude_loc}.{arg}")
                        elif isinstance(value, list) and k < len(value):
                            set_env(value, k, f"{exclude_loc}[{k}]")
                        elif not isinstance(value, list):
                            set_env(exclude, j, exclude_loc)
                    for j, value in enumerate(values):
                        # A list of values for a list of names
                        if isinstance(arg_name, list):
                            if isinstance(value, list) and k < len(value):
                                set_env(
                                    value,
                                    k,
                                    f"{loc}.iterate_over[{i}].values[{j}][{k}]",
                                )
                        else:
                            set_env(
                                values,
                                j,
                                f"{loc}.iterate_over[{i}].values[{j}]",
                            )
                    # Used in, e.g., its command or outputs, the value
                    # changes what the items run or make
                    rest = {
                        key: value
                        for key, value in stage.items()
                        if key not in ("environment", "iterate_over")
                    }
                    if len(references) > n_references and "{" + arg + "}" in (
                        json.dumps(rest, default=str)
                    ):
                        hints.append(
                            f"Stage '{name}' uses '{{{arg}}}' in more than its "
                            f"environment, so its items using '{new}' will "
                            "rerun"
                        )
            try:
                items_after = calkit.pipeline.get_iteration_items(
                    dict(stage), params
                )
            except Exception:
                items_after = {}
            if len(items_before) == len(items_after):
                for (a, a_values), (b, b_values) in zip(
                    items_before.items(), items_after.items()
                ):
                    if a != b:
                        item_renames[f"{name}@{a}"] = f"{name}@{b}"
                        # As it's named if its inputs are detected
                        get_item_name = calkit.pipeline.get_item_stage_name
                        item_renames[get_item_name(name, a)] = get_item_name(
                            name, b
                        )
                    # A scheduler's job is named by the values themselves
                    a_job = get_job_name(name, stage, a_values)
                    b_job = get_job_name(name, stage, b_values)
                    if a_job is not None and b_job is not None:
                        if a_job != b_job:
                            job_renames[a_job] = b_job
            if stage.get("detect_inputs"):
                with contextlib.suppress(Exception):
                    detected_moves += [
                        (posixpath.join(folder, a), posixpath.join(folder, b))
                        for folder in dict.fromkeys(
                            ["", stage.get("wdir") or ""]
                        )
                        for a, b in zip(
                            calkit.pipeline.get_detect_units(
                                name, stage_before, params
                            ),
                            calkit.pipeline.get_detect_units(
                                name, dict(stage), params
                            ),
                        )
                        if a != b
                    ]
        # Stages reading what one of those items makes
        for name, stage in stages.items():
            for i, item in enumerate(
                (stage.get("inputs") or []) if isinstance(stage, dict) else []
            ):
                item_name = (
                    item.get("from_stage_outputs")
                    if isinstance(item, dict)
                    else None
                )
                if item_name in item_renames:
                    item["from_stage_outputs"] = item_renames[item_name]
                    references.append(
                        (
                            f"pipeline.stages.{name}.inputs[{i}]"
                            ".from_stage_outputs",
                            item_name,
                            item_renames[item_name],
                        )
                    )
        # Notebooks
        for i, notebook in enumerate(ck_info.get("notebooks") or []):
            if isinstance(notebook, dict):
                set_env(notebook, "environment", f"notebooks[{i}].environment")
        # Its lock, which stages depend on, wherever it's kept for its kind
        lock_dir = ".calkit/env-locks"
        path_moves: list[tuple[str, str]] = [
            (f"{lock_dir}/{old}", f"{lock_dir}/{new}")
        ] + [
            (f"{lock_dir}/{old}{ext}", f"{lock_dir}/{new}{ext}")
            for ext in (".json", ".txt", ".yml", ".yaml")
        ]
        # The default logs of an iterated stage's jobs, named after them
        log_dir = ".calkit/scheduler/logs"
        path_moves += [
            (f"{log_dir}/{a}.out", f"{log_dir}/{b}.out")
            for a, b in job_renames.items()
        ]
        path_moves += detected_moves
        # And a switch's options without names of their own
        if isinstance(env, dict):
            path_moves += [
                (f"{lock_dir}/{old}.{n}{ext}", f"{lock_dir}/{new}.{n}{ext}")
                for n in range(1, len(env.get("switch") or []) + 1)
                for ext in ("", ".json", ".txt", ".yml", ".yaml")
            ]
        moved_inputs, path_hints = _move_input_paths(stages, path_moves)
        references += moved_inputs
        hints += path_hints
        new_cmds = _get_new_cmds(old_info, ck_info, get_new_name)
        # Say what will change, or did, and do it
        verb = "Would update" if dry_run else "Updated"
        typer.echo(f"{verb} calkit.yaml:")
        for location, old_value, new_value in references:
            if old_value:
                typer.echo(f"  {location}: {old_value} -> {new_value}")
            else:
                typer.echo(f"  {location}: {new_value} (added)")
        changed_paths = _move_paths(repo, path_moves, dry_run)
        changed_paths += _update_run_records(
            get_new_name, edit_cmd, edit_path, dry_run, edit_run=edit_run
        )
        # The hashes of specs its lock was made from, by the lock's path
        hashes_path = ".calkit/env-spec-hashes.json"
        if os.path.isfile(hashes_path):
            with open(hashes_path, encoding="utf-8") as f:
                hashes = json.load(f)
            new_hashes = {edit_path(k): v for k, v in hashes.items()}
            if new_hashes != hashes:
                typer.echo(f"{verb} {hashes_path}")
                changed_paths.append(hashes_path)
                if not dry_run:
                    with open(
                        hashes_path, "w", encoding="utf-8", newline="\n"
                    ) as f:
                        json.dump(new_hashes, f, indent=2, sort_keys=True)
                        f.write("\n")
        for name in dict.fromkeys(switches):
            hints.append(
                f"Switch '{name}' names its options in its lock, so stages "
                "using it will rerun"
            )
        for hint in dict.fromkeys(hints):
            warn(hint)
        _warn_if_verified(ck_info)
        if dry_run:
            return
        calkit.save_calkit_info(ck_info)
        changed_paths.append("calkit.yaml")
        changed_paths += _compile_pipeline(ck_info)
        changed_paths += _update_superproject(project_dir)
        if not no_commit:
            if not _commit_paths(
                repo, changed_paths, f"Rename environment {old} to {new}"
            ):
                raise typer.Exit(1)

"""CLI for renaming objects, updating what refers to them."""

from __future__ import annotations

import contextlib
import json
import os
import posixpath
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from typing_extensions import Annotated

from calkit.cli import AliasGroup, raise_error, warn

if TYPE_CHECKING:
    import git

rename_app = typer.Typer(cls=AliasGroup, no_args_is_help=True)


def _commit_paths(
    repo: git.Repo,
    paths: list[str],
    message: str,
    new_paths: list[str] | None = None,
) -> None:
    """Commit what changed at project paths, and nothing else staged.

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
            repo.git.add("--update", "--", path)
    for path in abs_new_paths:
        with contextlib.suppress(gitpython.GitCommandError):
            repo.git.add("--all", "--", path)
    pathspec = list(dict.fromkeys(abs_paths + abs_new_paths))
    staged = repo.git.diff(
        "--staged", "--name-only", "--no-renames", "-z", "--", *pathspec
    ).split("\0")
    top_dir = str(repo.working_tree_dir)
    staged_paths = [os.path.join(top_dir, p) for p in staged if p]
    if staged_paths:
        repo.git.commit("-m", message, "--", *staged_paths)


@rename_app.command(name="path")
def rename_path(
    src: Annotated[str, typer.Argument(help="File or folder to move.")],
    dst: Annotated[
        str,
        typer.Argument(help="Where to move it, or a folder to move it into."),
    ],
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help=(
                "Move it even if a stage writes it, leaving the stage's code "
                "to change by hand."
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
        bool, typer.Option("--no-commit", help="Do not commit the changes.")
    ] = False,
) -> None:
    """Move or rename a file or folder, updating what refers to it.

    It's moved with Git or DVC if either tracks it, and its paths are
    updated in calkit.yaml, e.g., stages' scripts, inputs, and outputs,
    figures, publications, and the showcase, and in the LaTeX documents
    stages build, e.g., in `\\ckfigure` and `\\includegraphics`.
    Moving a document's source also moves the PDF it's built into.

    A stage's code writes its outputs, so moving one takes `--force`, and
    changing the code to write it where it's moved.
    """
    import calkit.dvc
    import calkit.dvc.zip
    import calkit.git
    import calkit.latex
    from calkit.models.pipeline import (
        LatexStage,
        WordToPdfStage,
        compile_output_template,
    )

    def get_built_path(stage: Any) -> str | None:
        """Where Calkit builds a stage's document into a PDF, if it does,
        relative to the project."""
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
        wdir = stage.get("wdir") or ""
        return posixpath.normpath(posixpath.join(wdir, path))

    def get_tracker(path: str) -> str | None:
        """What tracks a path: DVC with its own .dvc file, or Git."""
        if os.path.isfile(path + ".dvc"):
            return "DVC"
        if os.path.lexists(path) and repo.git.ls_files(
            "--", os.path.abspath(path)
        ):
            return "Git"
        return None

    def get_new_path(path: str) -> str:
        for move_src, move_dst in moves:
            moved = calkit.get_moved_path(path, move_src, move_dst)
            if moved is not None:
                return moved
        return path

    def mentions(path: str, names: list[str]) -> bool:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            return False
        return any(
            re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", text)
            for name in names
        )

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
                if entry and not re.search(r"^[#!]|[*?\[]", entry):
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
            text = ""
            if os.path.isfile(".gitignore"):
                with open(".gitignore", encoding="utf-8") as f:
                    text = f.read()
            if text and not text.endswith("\n"):
                text += "\n"
            calkit.write_text(".gitignore", text + "\n".join(to_root) + "\n")
            changed.append(".gitignore")
        return list(dict.fromkeys(changed))

    # Paths relative to the project, as calkit.yaml has them, resolving only
    # the folder they're in, since a link is moved as itself
    project_dir = calkit.find_project_dir()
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
    with calkit.in_project(project_dir):
        repo = calkit.git.get_repo()
        for path in (src_path, dst_path):
            if path == "." or path.startswith("../"):
                raise_error(f"{path} isn't in the project")
        if src_path.split("/")[0] in (
            "calkit.yaml",
            "dvc.yaml",
            "dvc.lock",
            ".calkit",
            ".dvc",
            ".git",
        ):
            raise_error(f"{src_path} is Calkit's and can't be moved")
        # Only the case of the name changing, on a file system that ignores
        # it, is the same file under both names
        same_file = (
            os.path.lexists(src_path)
            and os.path.lexists(dst_path)
            and os.path.samefile(src_path, dst_path)
        )
        if os.path.isdir(dst_path) and not same_file:
            dst_path = posixpath.join(dst_path, posixpath.basename(src_path))
            same_file = False
        if dst_path == src_path:
            raise_error(f"{src_path} is already there")
        if dst_path.startswith(src_path + "/"):
            raise_error(f"Can't move {src_path} into itself")
        if (os.path.lexists(dst_path) and not same_file) or os.path.isfile(
            dst_path + ".dvc"
        ):
            raise_error(f"{dst_path} already exists")
        for zip_path in calkit.dvc.zip.get_zip_path_map():
            if calkit.get_moved_path(
                zip_path, src_path, dst_path
            ) is not None or src_path.startswith(zip_path + "/"):
                raise_error(
                    f"{zip_path} is stored as a zip with DVC, which can't be "
                    "moved yet"
                )
        ck_info = calkit.load_calkit_info()
        old_info = calkit.load_calkit_info(read_only=True)
        moves = [(src_path, dst_path)]
        references = calkit.move_path_references(ck_info, src_path, dst_path)
        if not os.path.lexists(src_path) and get_tracker(src_path) is None:
            if not references:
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
        old_stages = (old_info.get("pipeline") or {}).get("stages") or {}
        new_stages = (ck_info.get("pipeline") or {}).get("stages") or {}
        written = []
        for name, stage in old_stages.items():
            if not isinstance(stage, dict):
                continue
            built = get_built_path(stage)
            new_built = get_built_path(new_stages.get(name))
            if built is not None and new_built is not None:
                moved_built = calkit.get_moved_path(built, src_path, dst_path)
                if moved_built is None and new_built != built:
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
            wdir = stage.get("wdir") or ""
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
                "Stages write what would move, so their code has to change "
                "too; move with --force, then change it:\n"
                + "\n".join(
                    f"- {out_path} by stage '{name}'"
                    for name, out_path in written
                )
            )
        # A built PDF is referred to by its own path, e.g., a publication's
        for move_src, move_dst in moves[1:]:
            references += calkit.move_path_references(
                ck_info, move_src, move_dst
            )
        # Paths in the LaTeX documents stages build, which are found from
        # where they are now, and saved where they're moved
        doc_edits: dict[str, tuple[str, list[tuple[str, str]]]] = {}
        hints = []
        for name, stage in old_stages.items():
            if not isinstance(stage, dict) or stage.get("kind") != "latex":
                continue
            wdir = stage.get("wdir") or ""
            target = posixpath.normpath(
                posixpath.join(wdir, str(stage.get("target_path")))
            )
            new_target = get_new_path(target)
            sources = [target] + [
                p
                for p in calkit.latex.detect_inputs(target)
                if p.endswith(".tex")
            ]
            for source in sources:
                if source in doc_edits:
                    continue
                try:
                    with open(source, encoding="utf-8") as f:
                        text = f.read()
                except (OSError, UnicodeDecodeError):
                    continue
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
                changes = []
                for move_src, move_dst in moves:
                    text, moved = calkit.latex.move_references(
                        text,
                        move_src,
                        move_dst,
                        dirs,
                        exists=lambda p: (
                            os.path.exists(p) or os.path.isfile(p + ".dvc")
                        ),
                    )
                    changes += moved
                if changes:
                    doc_edits[source] = (text, changes)
            target_dir = posixpath.dirname(target)
            if posixpath.dirname(new_target) != target_dir and (
                calkit.get_moved_path(target_dir, src_path, dst_path) is None
            ):
                hints.append(
                    f"{new_target} is in another folder now, so check the "
                    "paths it includes relative to it"
                )
        # What can't be updated safely is pointed out instead, e.g., a
        # script reading the path
        for name, stage in old_stages.items():
            if not isinstance(stage, dict):
                continue
            wdir = stage.get("wdir") or ""
            names = [src_path]
            if wdir:
                names.append(posixpath.relpath(src_path, wdir))
            command = stage.get("command")
            if isinstance(command, str) and any(n in command for n in names):
                hints.append(
                    f"Stage '{name}' has {src_path} in its command; change "
                    "it if it refers to what moved"
                )
            new_args = (new_stages.get(name) or {}).get("args") or []
            for arg, new_arg in zip(stage.get("args") or [], new_args):
                if arg == new_arg and isinstance(arg, str):
                    arg_path = posixpath.normpath(posixpath.join(wdir, arg))
                    if calkit.get_moved_path(arg_path, src_path, dst_path):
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
                folder = posixpath.dirname(file_path) or "."
                file_names = names + [posixpath.relpath(src_path, folder)]
                if mentions(file_path, file_names):
                    hints.append(
                        f"{file_path} mentions {src_path}; change it if it "
                        "refers to what moved"
                    )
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
        if references:
            verb = "Would update" if dry_run else "Updated"
            typer.echo(f"{verb} calkit.yaml:")
            for ref in references:
                typer.echo(f"  {ref.location}: {ref.old} -> {ref.new}")
        for source, (_, changes) in doc_edits.items():
            verb = "Would update" if dry_run else "Updated"
            typer.echo(f"{verb} {get_new_path(source)}:")
            for old, new in changes:
                typer.echo(f"  {old} -> {new}")
        if not dry_run:
            # What changes, to commit
            changed_paths = []
            new_paths = []
            # Move the files, then what refers to them
            for move_src, move_dst in moves:
                tracker = get_tracker(move_src)
                exists = os.path.lexists(move_src)
                if (not exists and tracker is None) or (
                    move_src != src_path and os.path.lexists(move_dst)
                ):
                    continue
                if posixpath.dirname(move_dst):
                    os.makedirs(posixpath.dirname(move_dst), exist_ok=True)
                if tracker == "DVC":
                    calkit.dvc.get_dvc_repo().move(move_src, move_dst)
                    # DVC changes the .gitignore files beside them too
                    for path in (move_src, move_dst):
                        new_paths.append(
                            posixpath.join(
                                posixpath.dirname(path), ".gitignore"
                            )
                        )
                    with contextlib.suppress(Exception):
                        repo.git.add(
                            "--all",
                            "--",
                            os.path.abspath(move_src + ".dvc"),
                            os.path.abspath(move_dst + ".dvc"),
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
            if references:
                calkit.save_calkit_info(ck_info)
                changed_paths.append("calkit.yaml")
            for source, (text, _) in doc_edits.items():
                calkit.write_text(get_new_path(source), text)
                changed_paths.append(get_new_path(source))
            # Overleaf sync's own record is keyed by the synced folder too
            if any(ref.location == "overleaf_sync" for ref in references):
                import calkit.overleaf

                sync_info_path = calkit.overleaf.get_sync_info_fpath()
                if os.path.isfile(sync_info_path):
                    with open(sync_info_path, encoding="utf-8") as f:
                        sync_info = json.load(f)
                    sync_info = {
                        get_new_path(k): v for k, v in sync_info.items()
                    }
                    with open(sync_info_path, "w", encoding="utf-8") as f:
                        json.dump(sync_info, f, indent=2)
                    changed_paths.append(sync_info_path)
            if not no_commit:
                _commit_paths(
                    repo,
                    changed_paths,
                    f"Move {src_path} to {dst_path}",
                    new_paths=new_paths,
                )
        for hint in dict.fromkeys(hints):
            warn(hint)
        if (
            any(ref.location.startswith("pipeline.") for ref in references)
            and not dry_run
        ):
            typer.echo(
                "Stages that use it will rerun the next time the pipeline runs"
            )

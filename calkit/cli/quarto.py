"""Commands for working with Quarto."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from typing_extensions import Annotated

from calkit.cli.core import raise_error, warn

if TYPE_CHECKING:
    import calkit.latex
    import calkit.quarto
    from calkit.models.pipeline import QuartoStage

# Runs a command in a directory, finding it on PATH as a shell would, e.g.,
# a 'quarto.cmd' on Windows
_RUN_IN_DIR = (
    "import os, shutil, subprocess, sys; os.chdir(sys.argv[1]); "
    "cmd = sys.argv[2:]; cmd[0] = shutil.which(cmd[0]) or cmd[0]; "
    "sys.exit(subprocess.call(cmd))"
)

quarto_app = typer.Typer(no_args_is_help=True)


def render_stage(
    stage_dir: str,
    stage: QuartoStage,
    quarto_args: list[str] | None = None,
    allow_machine_quarto: bool = False,
    no_check: bool = False,
) -> None:
    """Render a Quarto document as its pipeline stage does."""
    wdir = os.getcwd()
    os.chdir(os.path.join(stage_dir, stage.wdir or ""))
    try:
        render(
            target_path=stage.target_path,
            quarto_args=stage.args + (quarto_args or []),
            environment=stage.inner_environment,
            allow_machine_quarto=(
                allow_machine_quarto or stage.allows_machine_quarto
            ),
            to=stage.to,
            no_check=no_check,
        )
    finally:
        os.chdir(wdir)


@quarto_app.command(name="render")
def render(
    target_path: Annotated[
        str, typer.Argument(help="Path to the Quarto document to render.")
    ],
    quarto_args: Annotated[
        list[str] | None,
        typer.Argument(
            help="Extra arguments for 'quarto render', after '--', e.g., "
            "'-- --execute'."
        ),
    ] = None,
    environment: Annotated[
        str | None,
        typer.Option(
            "--environment",
            "-e",
            help=(
                "Environment to render in, which should provide Quarto, or "
                "`_system` for Quarto installed on this machine. Defaults to "
                "the environment of the document's quarto stage, if any."
            ),
        ),
    ] = None,
    allow_machine_quarto: Annotated[
        bool,
        typer.Option(
            "--allow-machine-quarto",
            help=(
                "Allow Quarto installed on this machine rather than in the "
                "environment, e.g., for a stage listing it as a requirement."
            ),
        ),
    ] = False,
    to: Annotated[
        str | None,
        typer.Option("--to", help="Output format, passed to 'quarto render'."),
    ] = None,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Don't check the environment is valid before rendering.",
        ),
    ] = False,
) -> None:
    """Render a Quarto document in an environment.

    Quarto has to come from the environment, so every machine renders with
    the same version, unless the project lists 'quarto' as a requirement or
    the environment is `_system`, i.e., this machine.
    If no environment or format is given and a pipeline `quarto` stage
    renders the document, its environment, format, arguments, and working
    directory are used.
    The values the document shows with the 'ckvalue' shortcode are checked
    first, where they and the figures, tables, and files it shows with
    'ckfigure', 'cktable', and 'ckinclude' came from is worked out, and the
    Quarto extension that shows them is written.
    """
    import calkit
    import calkit.environments
    import calkit.quarto
    from calkit.cli.main.core import run_in_env
    from calkit.markdown import MarkdownParseError, results_by_name

    # Without explicit environment or format, render as the document's stage
    if environment is None and to is None:
        import calkit.pipeline
        from calkit.models.pipeline import QuartoStage

        stage_dir, _, found = calkit.pipeline.find_document_stages(
            target_path, kinds=["quarto"]
        )
        matches = [s for _, s in found if isinstance(s, QuartoStage)]
        if stage_dir is not None and matches:
            s = matches[0]
            if len(matches) > 1:
                others = ", ".join(f"'{m.name}'" for m in matches[1:])
                warn(
                    f"Stages '{s.name}' and {others} all render "
                    f"{target_path}; rendering it as '{s.name}'"
                )
            render_stage(
                stage_dir=stage_dir,
                stage=s,
                quarto_args=quarto_args,
                allow_machine_quarto=allow_machine_quarto,
                no_check=no_check,
            )
            return
    # The project is wherever calkit.yaml is above the document, since a
    # stage renders from its working directory
    doc_path = os.path.abspath(target_path)
    project_dir = os.path.dirname(doc_path)
    while not os.path.isfile(os.path.join(project_dir, "calkit.yaml")):
        parent = os.path.dirname(project_dir)
        if parent == project_dir:
            raise_error(f"{target_path} isn't in a Calkit project")
        project_dir = parent
    ck_info = calkit.load_calkit_info(wdir=project_dir, read_only=True)
    # Named every time, since a default would change meaning as the project
    # gains environments
    if environment is None:
        names = list(ck_info.get("environments") or {}) + ["_system"]
        raise_error(
            "Name the environment to render in with '-e', one of: "
            + ", ".join(names)
        )
    problem = (
        None
        if allow_machine_quarto
        else calkit.environments.check_app_in_env(
            "quarto",
            environment,
            ck_info,
            wdir=project_dir,
            check_env=not no_check,
        )
    )
    if problem is not None and problem.startswith("Couldn't"):
        raise_error(problem)
    if problem is not None:
        raise_error(
            f"{problem}. Quarto is 'quarto' in a Conda or Pixi environment, "
            "and 'quarto-cli' in a uv or pip one"
        )
    text = calkit.quarto.read_document_text(target_path)
    if text is None:
        raise_error(f"{target_path} doesn't exist or can't be read")
    document_rel = os.path.relpath(doc_path, project_dir)
    try:
        values = calkit.quarto.extract_values(
            text, document_rel, results=results_by_name(ck_info)
        )
        if any(v.ref for v in values):
            from calkit.references.values import write_values_file

            write_values_file(ck_info, wdir=project_dir)
        if values:
            calkit.quarto.check_values(values, document_rel, wdir=project_dir)
        # Where its components and values came from is decided now, from
        # the pipeline as it stands, for the extension to show
        components = (
            calkit.quarto.extract_components(text)
            if calkit.quarto.has_components(text)
            else []
        )
        filter_problem = (
            calkit.quarto.get_filter_problem(
                text, document_rel, wdir=project_dir, to=to
            )
            if components
            else None
        )
        # Not working out where something came from leaves it shown
        # without, rather than stopping the render
        if (components or values) and filter_problem is None:
            try:
                calkit.quarto.write_provenance(
                    components,
                    document_rel,
                    ck_info,
                    wdir=project_dir,
                    values=values,
                )
            except Exception as e:
                warn(
                    f"Couldn't work out where what {target_path} shows came from: {e}"
                )
                # So the last render's record isn't shown as current
                record_path = os.path.join(
                    project_dir,
                    calkit.quarto.get_provenance_path(document_rel),
                )
                if os.path.isfile(record_path):
                    os.remove(record_path)
        if values or components:
            calkit.quarto.write_components(document_rel, wdir=project_dir)
    except (MarkdownParseError, ValueError) as e:
        raise_error(str(e))
    if filter_problem is not None:
        raise_error(filter_problem)
    cmd = ["quarto", "render", target_path]
    if to is not None:
        cmd += ["--to", to]
    cmd += quarto_args or []
    if environment == "_system":
        # Resolved first, so a 'quarto.cmd' shim is found on Windows
        cmd[0] = shutil.which("quarto") or "quarto"
        try:
            subprocess.check_call(cmd)
        except (OSError, subprocess.CalledProcessError) as e:
            raise_error(f"Rendering {target_path} failed: {e}")
    else:
        # The environment is defined relative to the project, but the
        # document and args are relative to where this was run, e.g., a
        # stage's working directory. Locally, Calkit's own interpreter goes
        # back there inside the environment to run Quarto, finding it on
        # PATH as a shell would; elsewhere, e.g., in a container, that's
        # the working directory relative to the project
        wdir = os.getcwd()
        env_kind = (
            (ck_info.get("environments") or {})
            .get(environment, {})
            .get("kind")
        )
        run_wdir = None
        if env_kind in calkit.environments.APP_CHECK_ENV_KINDS:
            cmd = [sys.executable, "-c", _RUN_IN_DIR, wdir] + cmd
        else:
            run_wdir = Path(os.path.relpath(wdir, project_dir)).as_posix()
            run_wdir = None if run_wdir == "." else run_wdir
        os.chdir(project_dir)
        try:
            run_in_env(
                cmd, env_name=environment, wdir=run_wdir, no_check=no_check
            )
        finally:
            os.chdir(wdir)


@quarto_app.command(name="to-docx")
def to_docx(
    target_path: Annotated[
        str, typer.Argument(help="Path to the Quarto document to export.")
    ],
    output: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            help="Where to write the .docx. Defaults to <doc>-for-review.docx.",
        ),
    ] = None,
    environment: Annotated[
        str | None,
        typer.Option(
            "--environment",
            "-e",
            help=(
                "Environment to render in, or `_system` for Quarto installed "
                "on this machine. Defaults to the environment of the "
                "document's quarto stage, if any."
            ),
        ),
    ] = None,
    comment_only: Annotated[
        bool,
        typer.Option("--comment-only", help="Lock the document to comments."),
    ] = False,
    force: Annotated[
        bool,
        typer.Option("--force", "-f", help="Overwrite an existing export."),
    ] = False,
    log: Annotated[
        bool,
        typer.Option(
            "--log",
            "-l",
            help=(
                "Also keep the export record in the project, under "
                ".calkit/quarto/docx-exports, rather than only on this "
                "machine."
            ),
        ),
    ] = False,
) -> None:
    """Export a Word copy of a Quarto document for review.

    Runs the document's pipeline stage first, so what it shows is up to
    date, then renders it to Word and records inside the file which source
    line each paragraph came from and the text as sent, so ``merge-docx``
    can bring edits and comments back.
    """
    import uuid

    import calkit
    import calkit.docx
    import calkit.docx_export
    import calkit.docx_merge
    import calkit.latex
    import calkit.pipeline
    import calkit.quarto
    from calkit.models.pipeline import QuartoStage

    if not calkit.quarto.is_quarto(target_path):
        raise_error(f"{target_path} is not a .qmd file")
    if not os.path.isfile(target_path):
        raise_error(f"{target_path} does not exist")
    if calkit.docx.find_pandoc() is None:
        raise_error(
            "Exporting equations requires Pandoc; run 'calkit install pandoc'"
        )
    output = os.path.abspath(
        output or str(Path(target_path).with_suffix("")) + "-for-review.docx"
    )
    if os.path.exists(output) and not force:
        raise_error(f"{output} already exists; use --force to overwrite it")
    doc_path = os.path.abspath(target_path)
    project_dir, _, found = calkit.pipeline.find_document_stages(
        target_path, kinds=["quarto"]
    )
    if project_dir is None:
        raise_error(f"{target_path} isn't in a Calkit project")
    assert project_dir is not None
    stages = [s for _, s in found if isinstance(s, QuartoStage)]
    stage = stages[0] if stages else None
    if stage is not None:
        typer.echo(f"Running stage {stage.name} to make sure it's up to date")
        try:
            subprocess.run(
                [sys.executable, "-m", "calkit", "run", str(stage.name)],
                check=True,
                cwd=project_dir,
            )
        except subprocess.CalledProcessError:
            raise_error(f"Stage {stage.name} failed")
    # Everything recorded is relative to the project
    os.chdir(project_dir)
    source = Path(
        os.path.relpath(doc_path, os.path.realpath(project_dir))
        if os.path.realpath(doc_path) == doc_path
        else os.path.relpath(
            os.path.realpath(doc_path), os.path.realpath(project_dir)
        )
    ).as_posix()
    wdir = (stage.wdir if stage is not None else None) or "."
    # Somewhere an environment that only has the project can read it, and
    # named from the document's folder, where Pandoc runs
    calkit.ensure_local_dir()
    filter_path = os.path.join(calkit.LOCAL_DIR, "docx-review.lua")
    calkit.write_text(filter_path, calkit.quarto.REVIEW_FILTER_LUA)
    doc_dir = os.path.dirname(source)
    filter_arg = Path(os.path.relpath(filter_path, doc_dir or ".")).as_posix()
    # Quarto writes beside the document or in its project's output folder
    bare_name = f"{Path(source).stem}-{uuid.uuid4().hex[:8]}.docx"
    quarto_dir = calkit.quarto.get_quarto_dir(source) or "."
    bare = None
    os.chdir(wdir)
    try:
        render(
            target_path=Path(os.path.relpath(source, wdir)).as_posix(),
            quarto_args=(stage.args if stage is not None else [])
            + ["--output", bare_name, "--lua-filter", filter_arg],
            environment=environment
            or (stage.inner_environment if stage is not None else None),
            allow_machine_quarto=(
                stage is not None and stage.allows_machine_quarto
            ),
            to="docx",
        )
    finally:
        os.chdir(project_dir)
    for folder, dirs, names in os.walk(quarto_dir):
        dirs[:] = [d for d in dirs if not d.startswith((".", "node_modules"))]
        if bare_name in names:
            bare = os.path.join(folder, bare_name)
            break
    if bare is None:
        raise_error("Quarto didn't write a Word document")
    assert bare is not None
    try:
        doc = calkit.docx.Document(bare)
    finally:
        os.remove(bare)
    doc.path = Path(os.path.relpath(output)).as_posix()
    lines = calkit.quarto.flatten(source)
    blks = calkit.quarto.blocks(lines)
    w_tbl = calkit.docx._tag(calkit.docx.W, "tbl")
    m_omath = calkit.docx._tag(calkit.docx.M, "oMath")
    paras = doc.paragraphs
    matched = calkit.latex.align(
        [p.text for p in paras],
        [b for b in blks if not b.display and not calkit.quarto.is_note(b)],
    )
    # A cell of a few characters matches nothing by itself, so it goes with
    # the rest of its table
    table_of = {
        p: n for n, t in enumerate(doc.doc.iter(w_tbl)) for p in t.iter()
    }
    block_for_table = {
        table_of[p.element]: b
        for p, b in zip(paras, matched)
        if p.element in table_of and b is not None and b.floating
    }
    for i, p in enumerate(paras):
        if p.element is None:
            continue
        table_blk = block_for_table.get(table_of.get(p.element, -1))
        if table_blk is not None and p.text in table_blk.text:
            matched[i] = table_blk
    original: dict[str, str] = {}
    para_for_block: dict[int, Any] = {}
    seen: dict[str, int] = {}
    placed_math: list[tuple[str, int, Any]] = []
    unanchored = 0
    for i, (p, blk) in enumerate(zip(paras, matched)):
        if p.element is None:
            continue
        if blk is None:
            unanchored += 1
            name = f"{calkit.docx_merge.UNTYPED_BOOKMARK}{unanchored}"
        else:
            name = calkit.latex.make_bookmark_name(blk.path, blk.lineno)
            seen[name] = seen.get(name, 0) + 1
            if seen[name] > 1:
                name = f"{name}_{seen[name]}"
            para_for_block.setdefault(id(blk), p.element)
            # Its math is its source's in order, where there's as much
            maths = [el for el in p.element if el.tag == m_omath]
            src = "\n".join(ln.text for ln in blk.lines)
            if len(maths) == len(calkit.quarto.find_inline_math(src)):
                placed_math += [(name, k, el) for k, el in enumerate(maths)]
        doc.add_bookmark(p.element, name, 9000 + i)
        original[name] = p.text
    # Display math has no text, so it's matched by its LaTeX, in order
    listed = {p.element for p in paras}
    displays = []
    for el in doc.doc.iter(calkit.docx._tag(calkit.docx.W, "p")):
        math = next(el.iter(m_omath), None) if el not in listed else None
        if math is not None:
            displays.append((el, math))
    read_back = calkit.docx.omml_to_latex(
        [m for _, m in displays] + [el for *_, el in placed_math]
    )
    equations: dict[str, str] = {}
    left = [b for b in blks if b.display]
    for i, ((el, _), tex) in enumerate(zip(displays, read_back)):
        at = next(
            (
                k
                for k, b in enumerate(left)
                if tex and calkit.latex.math_similarity(b, tex) >= 0.6
            ),
            None,
        )
        if at is None or tex is None:
            continue
        blk = left[at]
        left = left[at + 1 :]
        name = calkit.latex.make_bookmark_name(blk.path, blk.lineno)
        doc.add_bookmark(el, name, 9000 + len(paras) + i)
        equations[name] = tex
        para_for_block[id(blk)] = el
    inline: dict[str, list[tuple[int, str]]] = {}
    for (name, k, _), tex in zip(placed_math, read_back[len(displays) :]):
        if tex is not None:
            inline.setdefault(name, []).append((k, tex))
    record = calkit.docx_export.save(
        doc,
        source=source,
        lines=lines,
        blks=blks,
        para_for_block=para_for_block,
        original=original,
        equations=equations,
        inline=inline,
        figures={
            path: calkit.get_md5(path)
            for f in calkit.quarto.find_shown_figures(
                lines, source, os.path.isfile
            )
            for path in f.paths
        },
        engine="quarto",
        unanchored=unanchored,
        inline_equations=sum(len(v) for v in inline.values()),
        comment_only=comment_only,
        log=log,
    )
    typer.echo(
        f"Wrote {record.docx} ({len(paras) - unanchored} paragraphs "
        f"anchored, {unanchored} not typed in the source, "
        f"{record.comments_exported} comments, {len(equations)} equations, "
        f"{record.inline_equations} inline)"
    )


@quarto_app.command(name="merge-docx")
def merge_docx(
    docx_path: Annotated[str, typer.Argument(help="Reviewed .docx to merge.")],
    no_comments: Annotated[
        bool,
        typer.Option(
            "--no-comments", help="Don't write comments to the .qmd."
        ),
    ] = False,
    log: Annotated[
        bool,
        typer.Option(
            "--log",
            "-l",
            help=(
                "Also keep the merge record in the project, under "
                ".calkit/quarto/docx-merges, rather than only on this "
                "machine."
            ),
        ),
    ] = False,
) -> None:
    """Merge a reviewed Word document back into the Quarto source.

    Accepted changes are applied. Tracked changes not yet accepted or
    rejected, and edits to what isn't typed in the source, e.g., values,
    citations, and what code prints, are left alone with a warning.
    Comments become comment threads in the document.
    """
    from calkit.cli.latex import run_docx_merge

    run_docx_merge(docx_path, no_comments=no_comments, log=log)


def find_comment_file(path: str | None, id: str | None) -> str | None:
    """The Quarto document a comment command is for, or None if it's for
    another kind of document."""
    import calkit
    import calkit.quarto

    if path is not None:
        return path if path.lower().endswith(".qmd") else None
    if id is None:
        return None
    return calkit.quarto.find_comment_path(calkit.load_calkit_info(), id)


def edit_comment(
    path: str,
    id: str | None,
    line: int | None,
    reply: calkit.latex.Entry | None = None,
    resolved: bool | None = None,
    delete: bool = False,
) -> calkit.quarto.QuartoComment:
    """Reply to, resolve or reopen, or delete one thread in a Quarto
    document and write it back, giving the thread an ID if it had none."""
    import calkit
    import calkit.quarto

    if (id is None) == (line is None):
        raise_error("Specify one of --id or --line")
    if not os.path.isfile(path):
        raise_error(f"{path} does not exist")
    text = Path(path).read_text(encoding="utf-8")
    comment = calkit.quarto.find_comment(text, id=id, line=line)
    if comment is None:
        raise_error(f"No comment thread in {path} at {id or line}")
    if delete:
        text = calkit.quarto.delete_comment(text, comment)
    else:
        if reply is not None:
            comment.entries.append(
                calkit.quarto.CommentEntry(
                    reply.author, reply.text, reply.email, reply.date
                )
            )
        if resolved is not None:
            comment.resolved = resolved
        comment.id = comment.id or calkit.quarto.new_comment_id()
        text = calkit.quarto.write_comment(text, comment)
    calkit.write_text(path, text)
    return comment

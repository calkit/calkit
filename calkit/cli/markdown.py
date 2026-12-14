"""Commands for working with Markdown."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import typer
from typing_extensions import Annotated

import calkit
from calkit.cli import raise_error

markdown_app = typer.Typer(no_args_is_help=True)


@markdown_app.command(name="build")
def build(
    md_path: Annotated[
        str, typer.Argument(help="The Markdown file to build.")
    ],
    outputs: Annotated[
        list[str],
        typer.Option(
            "--output",
            "-o",
            help="Where to write the PDF, or the LaTeX with a .tex "
            "extension; can be given more than once.",
        ),
    ],
    environment: Annotated[
        str | None,
        typer.Option(
            "--environment",
            "-e",
            help="Environment to run pandoc and LaTeX in, e.g., one using "
            "Calkit's LaTeX image, which includes both.",
        ),
    ] = None,
    template_path: Annotated[
        str | None, typer.Option("--template", help="Pandoc template.")
    ] = None,
    filters: Annotated[
        list[str] | None,
        typer.Option(
            "--filter", help="Pandoc Lua filter; can be given more than once."
        ),
    ] = None,
    pandoc_args: Annotated[
        list[str] | None,
        typer.Option(
            "--pandoc-arg",
            help="Another argument for pandoc; can be given more than once.",
        ),
    ] = None,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            "--no-env-check",
            help="Don't check the environment first.",
        ),
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print commands.")
    ] = False,
) -> None:
    """Build a Markdown file into a PDF with pandoc and LaTeX.

    Value markers are filled from their results files, which keeps the
    Markdown itself current too, and each value links to the question on
    the project's hub whose evidence cites it. The template gets the Calkit
    version and the project's URL as the ``calkit-version``,
    ``project-url``, and ``project`` variables.
    """
    import calkit.docx
    import calkit.latex
    import calkit.markdown
    from calkit.cli.latex import _tex_cmd

    def question_url(value: calkit.markdown.MarkdownValue) -> str | None:
        return calkit.markdown.get_question_url(value, ck_info, project_url)

    def to_latex(tex_path: str) -> None:
        # Images are pointed at from where the LaTeX is, by a filter that
        # runs before the others, so they see the paths LaTeX will
        build_dir = os.path.dirname(tex_path) or "."
        os.makedirs(build_dir, exist_ok=True)
        stem = Path(tex_path).stem
        src_path = f"{build_dir}/{stem}.pandoc.md"
        with open(src_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(
                calkit.markdown.prepare_for_pdf(
                    text, md_path, link=question_url, results=results
                )
            )
        prefix = Path(os.path.relpath(md_dir, build_dir)).as_posix()
        repoint = f"{build_dir}/{stem}.images.lua"
        with open(repoint, "w", encoding="utf-8", newline="\n") as f:
            f.write(calkit.markdown.image_prefix_filter(prefix))
        args = [src_path, "-o", tex_path, "--standalone"]
        if template_path is not None:
            args += ["--template", template_path]
        for path in [repoint, *(filters or [])]:
            args += ["--lua-filter", path]
        args += [f"--variable=calkit-version:{version}"]
        if project_url is not None:
            args += [
                f"--variable=project-url:{project_url}",
                f"--variable=project:{project_url.split('://', 1)[1]}",
            ]
        args += pandoc_args or []
        if environment is not None:
            cmd = _tex_cmd(
                ["pandoc", *args], environment, no_check, verbose, dep="pandoc"
            )
        else:
            pandoc = calkit.docx.find_pandoc()
            if pandoc is None:
                raise_error(
                    "Pandoc is needed; name an environment that has it, "
                    "e.g., one using Calkit's LaTeX image, or install it"
                )
            cmd = [pandoc, *args]
        try:
            subprocess.check_call(cmd)
        except subprocess.CalledProcessError:
            raise_error(f"Pandoc failed to convert {md_path}")

    for output in outputs:
        if not output.endswith((".pdf", ".tex")):
            raise_error("Outputs must be .pdf or .tex files")
    # Paths go into the build directory's, so they have to be the
    # project's own
    rel = os.path.relpath(md_path)
    if rel == ".." or rel.startswith(".." + os.sep) or os.path.isabs(rel):
        raise_error(f"{md_path} isn't in this project")
    md_path = Path(rel).as_posix()
    md_dir = os.path.dirname(md_path) or "."
    ck_info = calkit.load_calkit_info()
    results = calkit.markdown.results_by_name(ck_info)
    project_url = calkit.markdown.get_project_url(ck_info)
    # A local version's commit is the project's own, which isn't Calkit's,
    # and a development build's count of commits since the last release
    # changes with every commit, which would change the PDF on every rebuild
    version = re.sub(r"\.dev\d+$", ".dev", calkit.__version__.split("+")[0])
    with open(md_path, encoding="utf-8") as f:
        text = f.read()
    try:
        text, changed = calkit.markdown.set_values(
            text, md_path, results=results
        )
    except calkit.markdown.MarkdownParseError as e:
        raise_error(str(e))
    if changed:
        with open(md_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    for output in outputs:
        if output.endswith(".tex"):
            to_latex(output)
    if not any(o.endswith(".pdf") for o in outputs):
        return
    # A PDF is built in the machine-local directory, which is kept out of
    # version control, and dated by the file's last commit rather than the
    # build directory's, which has none of its own
    build_dir = Path(
        calkit.ensure_local_dir(), "markdown", md_path, "pdf"
    ).as_posix()
    tex_path = f"{build_dir}/{Path(md_path).stem}.tex"
    to_latex(tex_path)
    cmd = [sys.executable, "-m", "calkit", "latex", "build"]
    if environment is not None:
        cmd += ["-e", environment]
    if no_check:
        cmd += ["--no-check"]
    env = os.environ.copy()
    epoch = calkit.latex.get_source_date_epoch(md_path)
    if epoch is not None:
        env["SOURCE_DATE_EPOCH"] = epoch
    # A document can fail after it's typeset, e.g., one that checks its
    # length, so what a failed build got as far as is worth a look, and
    # without an older PDF there it can't be mistaken for one
    pdf = Path(tex_path).with_suffix(".pdf")
    pdf.unlink(missing_ok=True)
    try:
        subprocess.check_call(cmd + [tex_path], env=env)
    except subprocess.CalledProcessError:
        if pdf.is_file():
            raise_error(
                f"LaTeX failed to build {tex_path}; the PDF it got as far "
                f"as is at {pdf.as_posix()}"
            )
        raise_error(f"LaTeX failed to build {tex_path}")
    for output in outputs:
        if output.endswith(".pdf"):
            if os.path.dirname(output):
                os.makedirs(os.path.dirname(output), exist_ok=True)
            shutil.copyfile(pdf, output)

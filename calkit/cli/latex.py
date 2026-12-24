"""Commands for working with LaTeX."""

from __future__ import annotations

import base64
import glob
import hashlib
import json
import os
import re
import shutil
import string
import subprocess
import sys
from collections.abc import Callable, Iterator
from copy import deepcopy
from pathlib import Path

import typer
from typing_extensions import Annotated

import calkit
import calkit.latex
from calkit.cli import load_dotenv, raise_error, warn

latex_app = typer.Typer(no_args_is_help=True)


@latex_app.command(name="from-json")
def from_json(
    input_fpaths: Annotated[
        list[str], typer.Argument(help="Input JSON file path(s).")
    ],
    output_fpaths: Annotated[
        list[str],
        typer.Option("--output", "-o", help="Output LaTeX file path(s)."),
    ],
    command_name: Annotated[
        str | None,
        typer.Option("--command", help="Command name to use in LaTeX output."),
    ] = None,
    keys: Annotated[
        list[str] | None,
        typer.Option(
            "--key",
            help=(
                "Key to expose, dotted to reach into nested output, e.g., "
                "'cases.a.cp'. Repeatable. Without any, every top-level key "
                "is exposed."
            ),
        ),
    ] = None,
    formats: Annotated[
        list[str] | None,
        typer.Option(
            "--format",
            help=(
                "Value to add, as NAME=FORMAT, e.g., "
                "'pct={a:.1%}'. Repeatable."
            ),
        ),
    ] = None,
    base64_formats: Annotated[
        list[str] | None,
        typer.Option(
            "--format-base64",
            help=(
                "Like --format, with FORMAT base64-encoded, for one a shell "
                "would change, e.g., with '$'. Repeatable."
            ),
        ),
    ] = None,
    fmt_json: Annotated[
        str | None,
        typer.Option(
            "--format-json",
            help=(
                "Additional JSON input to use for formatting. "
                "Can be used to add extra keys with simple expressions, etc."
            ),
        ),
    ] = None,
):
    """Convert a JSON file to LaTeX.

    This is useful for referencing calculated values in LaTeX documents.
    """
    import arithmetic_eval
    import json2latex

    # Validate some stuff
    if fmt_json is not None:
        try:
            fmt_dict = json.loads(fmt_json)
        except json.JSONDecodeError:
            raise_error("Format JSON is not valid JSON")
    else:
        fmt_dict = {}
    for fmt in formats or []:
        name, sep, fmt_string = fmt.partition("=")
        if not sep or not name:
            raise_error(f"Format '{fmt}' is not NAME=FORMAT")
        fmt_dict[name] = fmt_string
    for fmt in base64_formats or []:
        name, sep, encoded = fmt.partition("=")
        if not sep or not name:
            raise_error(f"Format '{fmt}' is not NAME=FORMAT")
        try:
            fmt_dict[name] = base64.b64decode(encoded, validate=True).decode()
        except ValueError:
            raise_error(f"Format for '{name}' is not valid base64")
    data = {}
    for input_fpath in input_fpaths:
        if not os.path.isfile(input_fpath):
            raise_error(f"Input file {input_fpath} does not exist")
        if not input_fpath.endswith(".json"):
            raise_error("Input file must be a JSON file")
        with open(input_fpath) as f:
            try:
                data_i = json.load(f)
                data.update(data_i)
            except json.JSONDecodeError:
                raise_error("Input JSON file is not valid JSON")
    # Named keys are looked up wherever they are, so a nested value can
    # reach the document without exposing everything around it
    if keys:
        from calkit.questions import resolve_key

        selected = {}
        for key in keys:
            try:
                selected[key] = resolve_key(data, key)
            except (KeyError, ValueError, IndexError, TypeError):
                raise_error(
                    f"Key '{key}' is not in " + ", ".join(input_fpaths)
                )
        data = selected
    for output_fpath in output_fpaths:
        if not output_fpath.endswith(".tex"):
            raise_error("Output file must be a .tex file")
    # Format the data
    formatted = deepcopy(data)
    for tex_var_name, fmt_string in fmt_dict.items():
        fmt_string = str(fmt_string)
        data_for_formatting = deepcopy(data)
        # Evaluate fields separately so dots in expressions aren't parsed as
        # attribute access by str.format.
        format_parts = []
        for i, (literal, field, format_spec, conversion) in enumerate(
            string.Formatter().parse(fmt_string)
        ):
            format_parts.append(literal.replace("{", "{{").replace("}", "}}"))
            if field is None:
                continue
            token = field.strip()
            try:
                data_for_formatting[f"_calkit_format_{i}"] = (
                    arithmetic_eval.evaluate(token, data)
                )
            except Exception:
                raise_error(
                    f"Error evaluating expression '{token}' for formatting"
                )
            field_string = f"_calkit_format_{i}"
            if conversion is not None:
                field_string += f"!{conversion}"
            if format_spec:
                field_string += f":{format_spec}"
            format_parts.append(f"{{{field_string}}}")
        formatted[tex_var_name] = "".join(format_parts).format(
            **data_for_formatting
        )
    for out_path in output_fpaths:
        # If no command is provided, use the output file name without extension
        if command_name is None:
            cmd_name = os.path.splitext(os.path.basename(out_path))[0]
        else:
            cmd_name = command_name
        # Create output directory if it doesn't exist
        outdir = os.path.dirname(out_path)
        if outdir:
            os.makedirs(outdir, exist_ok=True)
        with open(out_path, "w") as f:
            json2latex.dump(cmd_name, formatted, f)


def _tex_env_vars(source_date_epoch: str | None) -> dict[str, str]:
    r"""The environmental variables a TeX command needs, beyond the ambient.

    ``FORCE_SOURCE_DATE`` is what makes pdfTeX apply the date to
    ``\pdfcreationdate`` and friends, not only to the trailer ID.
    """
    if source_date_epoch is None:
        return {}
    return {
        "SOURCE_DATE_EPOCH": source_date_epoch,
        "FORCE_SOURCE_DATE": "1",
    }


@latex_app.command(name="from-questions")
def from_questions(
    output_fpaths: Annotated[
        list[str],
        typer.Option("--output", "-o", help="Output LaTeX file path(s)."),
    ],
    command_name: Annotated[
        str,
        typer.Option("--command", help="Command name to use in LaTeX output."),
    ] = "questions",
) -> None:
    """Write the project's questions and answers as a LaTeX command.

    Each question's text, hypothesis, answer, and notes are rendered from
    their evidence and exposed as, e.g., ``\\questions[staging.answer]``,
    keyed by the question's ``name`` or its 1-based position.
    """
    import json2latex

    import calkit.questions

    for out_path in output_fpaths:
        if not out_path.endswith(".tex"):
            raise_error("Output file must be a .tex file")
    ck_info = calkit.load_calkit_info()
    try:
        values = calkit.questions.latex_values(ck_info)
    except ValueError as e:
        raise_error(str(e))
    for out_path in output_fpaths:
        outdir = os.path.dirname(out_path)
        if outdir:
            os.makedirs(outdir, exist_ok=True)
        with open(out_path, "w") as f:
            json2latex.dump(command_name, values, f)


@latex_app.command(name="from-markdown")
def from_markdown(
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
    import calkit.markdown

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


def _tex_cmd(
    tex_cmd: list[str],
    environment: str | None,
    no_check: bool,
    verbose: bool,
    dep: str,
    env_vars: dict[str, str] | None = None,
) -> list[str]:
    """Wrap a TeX command so it runs wherever the project's TeX lives.

    In the project's Calkit environment if one was named, else directly if
    the tool is installed. Without either, callers use Calkit's default TeX
    Live environment, from ``_get_texlive_env``, instead. An environment
    may run in a container that mounts the working directory, so anything
    the command reads has to be inside the project -- which is why the
    diff builds its copy of the base revision there rather than in a temp
    directory.
    """
    env_vars = env_vars or {}
    if environment is not None:
        cmd = (
            ["calkit", "xenv", "--name", environment]
            + (["--no-check"] if no_check else [])
            # Named rather than inherited: the environment may run in a
            # container, which inherits nothing from here
            + [f"--env-var={k}={v}" for k, v in env_vars.items()]
            + ["--"]
            + tex_cmd
        )
    elif calkit.check_dep_exists(dep):
        cmd = tex_cmd
    else:
        # Callers run Calkit's default TeX Live themselves, with its
        # variables, before getting here
        raise_error(
            f"{dep} isn't installed; name an environment that has it, "
            "or install it"
        )
    if verbose:
        typer.echo(f"Running command: {cmd}")
    return cmd


def _get_texlive_env(
    environment: str | None, dep: str = "latexmk"
) -> tuple[str, dict] | None:
    """Return the TeX Live environment a build runs in directly, if it's
    one, prepared as 'calkit xenv' would.

    Without an environment, that's Calkit's default one, unless ``dep`` is
    installed, in which case the machine's TeX is used. The project's
    variables are set first, since a switch can pick by them, and a
    switch's machine lock is checked.
    """
    from calkit.environments import SWITCH_KIND, get_env
    from calkit.environments import texlive as env_texlive

    if environment is None:
        if calkit.check_dep_exists(dep):
            return None
        return (
            env_texlive.DEFAULT_ENV_NAME,
            dict(env_texlive.DEFAULT_ENVIRONMENT),
        )
    ck_info = calkit.load_calkit_info()
    load_dotenv()
    calkit.set_env_vars(ck_info=ck_info)
    texlive_env = env_texlive.get_selected_env(environment)
    envs = ck_info.get("environments", {})
    env = get_env(environment, envs)
    if texlive_env is not None and (env or {}).get("kind") == SWITCH_KIND:
        from calkit.cli.scheduler import _gate_switch_machine_lock

        assert env is not None
        _gate_switch_machine_lock(
            environment, env, texlive_env[0], envs, ck_info
        )
    return texlive_env


def _run_latexmk(
    latexmk_cmd: list[str],
    env_vars: dict[str, str],
    log_path: str,
    fdb_path: str,
    environment: str | None,
    texlive_env: tuple[str, dict] | None,
    no_check: bool,
    verbose: bool,
    quiet: bool = False,
) -> int:
    """Run latexmk where the project's TeX lives, fetching the TeX packages
    it's missing and retrying.

    Only where what's fetched is kept, i.e., a Docker environment built on
    Calkit's LaTeX image, or a TeX Live environment, whose lock gains the
    packages, including the default one used without an environment. A
    system TeX is
    the user's to manage, and anything installed in another container is
    gone when it exits. Returns latexmk's exit status.

    ``texlive_env`` is what ``_get_texlive_env`` returns for
    ``environment``. ``quiet`` hides latexmk's output, for a caller that
    reports what went wrong from the log itself.
    """
    import shlex

    from calkit.environments import texlive as env_texlive

    def in_tex(tex_cmd: list[str]) -> list[str]:
        # Where the build runs, so what's installed is what it sees
        return _tex_cmd(
            tex_cmd,
            environment=environment,
            no_check=True,
            verbose=verbose,
            dep="latexmk",
        )

    def can_fetch() -> bool:
        # A system TeX is the user's to manage
        if environment is None:
            return False
        envs = calkit.load_calkit_info().get("environments", {})
        if envs.get(environment, {}).get("kind") != "docker":
            return False
        # The image switches to the project's cache when it's there
        os.makedirs(calkit.latex.get_texmf_cache_dir(), exist_ok=True)
        out = subprocess.run(
            in_tex(["printenv", "TEXMFHOME"]), capture_output=True, text=True
        ).stdout.strip()
        return out.endswith("/.calkit/local/texmf")

    # A TeX Live environment gets the programs latexmk makes the PDF with,
    # e.g., XeTeX for a document set up for xelatex
    if texlive_env is not None:
        programs = [
            p
            for p in calkit.latex.get_latexmk_programs(latexmk_cmd)
            if p in env_texlive.PROGRAM_PACKAGES
        ]
        packages = [env_texlive.PROGRAM_PACKAGES[p] for p in programs]
        if packages:
            try:
                added = env_texlive.add_packages(*texlive_env, packages)
            except (ValueError, OSError) as e:
                raise_error(f"Environment '{texlive_env[0]}': {e}")
            if added:
                typer.echo(
                    "Added TeX Live packages to environment "
                    f"'{texlive_env[0]}' for {', '.join(programs)}: "
                    + ", ".join(added)
                )
    fetched: set[str] = set()
    fetchable = None
    # The packages the environment was last assembled from, since another
    # build may add to its lock meanwhile, e.g., the default one's
    built: set[str] = set()
    while True:
        if texlive_env is not None:
            built = set(
                (
                    env_texlive.read_lock(
                        env_texlive.get_lock_fpath(*texlive_env)
                    )
                    or {}
                ).get("packages", {})
            )
            # Directly rather than through 'calkit xenv', which would start
            # Calkit again, and checked each time, since adding packages
            # assembles a new environment
            try:
                view_dir = env_texlive.check(*texlive_env, verbose=verbose)
            except (ValueError, RuntimeError, OSError) as e:
                raise_error(f"Environment '{texlive_env[0]}': {e}")
            env = env_texlive.get_run_env_vars(view_dir) | env_vars
            cmd = env_texlive.get_run_cmd(latexmk_cmd, env)
            if verbose:
                typer.echo(f"Running command: {cmd}")
        else:
            cmd = _tex_cmd(
                latexmk_cmd,
                environment=environment,
                no_check=no_check,
                verbose=verbose,
                dep="latexmk",
                env_vars=env_vars,
            )
            env = os.environ | env_vars
        try:
            # No stdin, so anything else that asks for input fails rather
            # than waiting for an answer that never comes
            subprocess.run(
                cmd,
                env=env,
                check=True,
                capture_output=quiet,
                stdin=subprocess.DEVNULL,
            )
            return 0
        except subprocess.CalledProcessError as e:
            status = e.returncode
        try:
            with open(log_path, encoding="utf-8", errors="replace") as f:
                log = f.read()
        except OSError:
            return status
        # The files the build read, which latexmk records unless told not to
        try:
            fls_path = os.path.splitext(log_path)[0] + ".fls"
            with open(fls_path, encoding="utf-8", errors="replace") as f:
                fls = f.read()
        except OSError:
            fls = None
        # A file still missing after fetching it is one fetching can't fix
        missing = [
            f
            for f in calkit.latex.find_missing_tex_files(log, fls)
            if f not in fetched
        ]
        if not missing:
            return status
        # A TeX Live environment records what it was missing in its lock,
        # so the next build anywhere has it too
        if texlive_env is not None:
            tex_env_name, tex_env = texlive_env
            lock = env_texlive.read_lock(
                env_texlive.get_lock_fpath(tex_env_name, tex_env)
            )
            if lock is None:
                return status
            try:
                owners = env_texlive.find_packages_for_files(lock, missing)
                packages = list(dict.fromkeys(owners.values()))
                added = env_texlive.add_packages(
                    tex_env_name, tex_env, packages
                )
                # A package the build already had isn't what's wrong, but
                # one another build has added since is
                if not added and set(packages) <= built:
                    return status
                if added:
                    typer.echo(
                        "Added TeX Live packages to environment "
                        f"'{tex_env_name}' for {', '.join(owners)}: "
                        + ", ".join(added)
                    )
            except (ValueError, OSError) as e:
                warn(f"Could not add TeX Live packages: {e}")
                return status
            fetched.update(missing)
            if os.path.isfile(fdb_path):
                os.remove(fdb_path)
            continue
        if fetchable is None:
            fetchable = can_fetch()
        if not fetchable:
            return status
        packages = []
        for name in missing:
            out = subprocess.run(
                in_tex(["tlmgr", "search", "--global", "--file", f"/{name}"]),
                capture_output=True,
                text=True,
            ).stdout
            # Package names end with a colon; the paths under them are
            # indented, and the first one ending in the file is its owner
            owner = None
            for line in out.splitlines():
                if line.endswith(":") and not line.startswith((" ", "\t")):
                    owner = line[:-1]
                elif owner and line.strip().endswith(f"/{name}"):
                    packages.append(owner)
                    break
        packages = list(dict.fromkeys(packages))
        if not packages:
            return status
        typer.echo(
            f"Fetching TeX packages for {', '.join(missing)}: "
            f"{', '.join(packages)}"
        )
        install = in_tex(["tlmgr", "--usermode", "install", *packages])
        if verbose:
            typer.echo(f"Running command: {shlex.join(install)}")
        # A font's install fails at its last step, updating the font map,
        # which user mode can't do in this image, with the files already in
        # place and usable. Whether it worked is the retry's to say.
        if subprocess.run(install, capture_output=not verbose).returncode:
            if verbose:
                warn(f"tlmgr reported an error installing {packages}")
        fetched.update(missing)
        # Otherwise latexmk remembers the failure and won't try again
        if os.path.isfile(fdb_path):
            os.remove(fdb_path)


@latex_app.command(name="map-components")
def map_components(
    tex_file: Annotated[
        str, typer.Argument(help="The .tex file whose components to map.")
    ],
) -> None:
    """Map in components a LaTeX document includes with `\\ck*` commands."""
    for problem in calkit.latex.map_ck_components(tex_file):
        warn(f"{problem}; it will print as ??")


@latex_app.command(name="warm-cache")
def warm_cache(
    release: Annotated[
        int | None,
        typer.Option(
            "--release",
            help="TeX Live release, e.g., 2025; defaults to Calkit's.",
        ),
    ] = None,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
) -> None:
    """Download TeX Live's base packages and build its formats ahead of time.

    For a machine or image without a project yet, e.g., a dev container, so
    a TeX Live environment's first build doesn't have to.
    """
    from calkit.environments import texlive as env_texlive

    env: dict = {"kind": "texlive"}
    if release is not None:
        env["release"] = release
    try:
        view_dir = env_texlive.warm(env, verbose=verbose)
    except (ValueError, RuntimeError, OSError) as e:
        raise_error(str(e))
    typer.echo(f"TeX Live is ready in {view_dir}")


@latex_app.command(name="build")
def build(
    tex_file: Annotated[str, typer.Argument(help="The .tex file to compile.")],
    environment: Annotated[
        str | None,
        typer.Option(
            "--env",
            "-e",
            help=("Environment in which to run latexmk, if applicable."),
        ),
    ] = None,
    as_stage: Annotated[
        bool,
        typer.Option(
            "--as-stage",
            hidden=True,
            help=(
                "Build in the project's only TeX Live environment if no "
                "stage builds the document, for editors building every "
                "document with one command."
            ),
        ),
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            "--no-env-check",
            help=(
                "Don't check the environment is valid before running latexmk."
            ),
        ),
    ] = False,
    latexmk_rc_path: Annotated[
        str | None,
        typer.Option(
            "--latexmk-rc",
            "-r",
            help="Path to a latexmkrc file to use for compilation.",
        ),
    ] = None,
    output_dir: Annotated[
        str | None,
        typer.Option(
            "--output-dir",
            help=(
                "Directory for the compiled PDF, relative to the current "
                "directory. Passed to latexmk as -outdir."
            ),
        ),
    ] = None,
    aux_dir: Annotated[
        str | None,
        typer.Option(
            "--aux-dir",
            help=(
                "Directory for auxiliary files, relative to the current "
                "directory. Passed to latexmk as -auxdir."
            ),
        ),
    ] = None,
    latexmk_args: Annotated[
        list[str],
        typer.Option(
            "--latexmk-arg",
            help=(
                "Extra argument to pass through to latexmk. Repeat the option "
                "to pass more than one."
            ),
        ),
    ] = [],
    no_synctex: Annotated[
        bool,
        typer.Option(
            "--no-synctex",
            help="Don't generate synctex file for source-to-pdf mapping.",
        ),
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help=(
                "Force latexmk to recompile all files, even if they are up to "
                "date."
            ),
        ),
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
):
    """Build a PDF of a LaTeX document with latexmk.

    A document a pipeline stage builds is built as that stage does, i.e.,
    in its environment, with its options, and from its working directory,
    unless an environment, latexmkrc, or output or aux directory is given.
    Otherwise, if no environment is given, latexmk runs with TeX installed
    on this machine if available, or else in a TeX Live Docker container.
    """
    import time

    from calkit.environments import texlive as env_texlive

    def rel_to_tex_dir(path: str) -> str:
        """Express a current-directory-relative path from the .tex file's
        directory.

        Pure path arithmetic, since ``os.path.relpath`` resolves names like
        ``aux`` to devices on Windows.
        """
        cwd = os.getcwd()
        target = Path(os.path.normpath(os.path.join(cwd, path)))
        start = Path(os.path.normpath(os.path.join(cwd, tex_dir)))
        # On another drive, there's no relative path
        if os.path.normcase(target.anchor) != os.path.normcase(start.anchor):
            return target.as_posix()
        t = [os.path.normcase(p) for p in target.parts]
        s = [os.path.normcase(p) for p in start.parts]
        n = 0
        while n < min(len(t), len(s)) and t[n] == s[n]:
            n += 1
        return "/".join([".."] * (len(s) - n) + list(target.parts[n:])) or "."

    def find_fresh_logs(
        search_dir: str, log_name: str, since: float
    ) -> list[str]:
        """Find the logs named ``log_name`` under ``search_dir`` written
        since ``since``, outside hidden directories, e.g., ``.git``.
        """
        found = []
        for dirpath, dirnames, filenames in os.walk(search_dir):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            if log_name in filenames:
                path = os.path.join(dirpath, log_name)
                if os.path.getmtime(path) >= since:
                    found.append(path)
        return found

    # A document a pipeline stage builds builds as that stage does, unless
    # an option the stage sets is given
    stage_options = [environment, latexmk_rc_path, output_dir, aux_dir]
    if as_stage and any(v is not None for v in stage_options):
        raise_error(
            "--as-stage takes the environment and directories from the stage"
        )
    if all(v is None for v in stage_options):
        from typing import cast

        import click

        from calkit.models.pipeline import LatexStage
        from calkit.pipeline import find_document_stages

        doc_path = os.path.realpath(tex_file)
        found_dir, ck_info, found = find_document_stages(
            tex_file, kinds=["latex"]
        )
        matches = [s for _, s in found if isinstance(s, LatexStage)]
        if found_dir is not None and matches:
            project_dir = found_dir
            s = matches[0]
            if len(matches) > 1:
                others = ", ".join(f"'{m.name}'" for m in matches[1:])
                warn(
                    f"Stages '{s.name}' and {others} all build {tex_file}; "
                    f"building it as '{s.name}'"
                )
            args = ["-e", s.environment, *s.make_build_args()]
            for flag, given in [
                ("--no-check", no_check),
                ("--verbose", verbose),
                ("-f", force),
                ("--no-synctex", no_synctex),
            ]:
                if given and flag not in args:
                    args.append(flag)
            for arg in latexmk_args:
                args += ["--latexmk-arg", arg]
            wdir = os.getcwd()
            os.chdir(os.path.join(project_dir, s.wdir or ""))
            try:
                group = cast(click.Group, typer.main.get_command(latex_app))
                command = group.commands["build"]
                with command.make_context(
                    "build", args + [s.target_path]
                ) as ctx:
                    command.invoke(ctx)
            finally:
                os.chdir(wdir)
            return
        # An editor builds every document with the same command, so one no
        # stage builds gets the only TeX Live environment, or switch picking
        # one here, unless they pick different ones
        if as_stage:
            from calkit.environments import texlive as env_texlive

            if found_dir is None:
                raise_error(f"{tex_file} isn't in a Calkit project")
            project_dir = found_dir
            selected = {
                name: env_texlive.get_selected_env(name, wdir=project_dir)
                for name, env in (ck_info.get("environments") or {}).items()
                if isinstance(env, dict)
            }
            names = [n for n, env in selected.items() if env is not None]
            picked = {env[0] for env in selected.values() if env is not None}
            if len(picked) == 1:
                environment = next(
                    (name for name in names if name in picked), names[0]
                )
            tex_file = os.path.relpath(doc_path, project_dir)
            os.chdir(project_dir)
    # latexmk records a failed run in its file database and then refuses
    # to try again, reporting "Nothing to do" and exiting non-zero with no
    # PDF. Running it again is the first thing anyone does after a
    # failure, so the record is cleared when there is no PDF to show for
    # it, which makes a retry a real retry.
    tex_dir = os.path.dirname(tex_file) or "."
    stem = Path(tex_file).stem
    pdf_dir = output_dir if output_dir is not None else tex_dir
    # Components the document includes with calkit.sty's commands, e.g.,
    # \ckfigure, have to be beside it before TeX can read them
    for problem in calkit.latex.map_ck_components(tex_file):
        warn(f"{problem}; it will print as ??")
    # Plain \includegraphics counts as much as \ckfigure, and is fine
    # wherever the pipeline made the file. Paths are the enclosing
    # project's, wherever the build runs from, e.g., a stage's wdir
    root = os.path.abspath(tex_dir)
    while not os.path.isfile(os.path.join(root, "calkit.yaml")):
        parent = os.path.dirname(root)
        if parent == root:
            root = os.path.abspath(".")
            break
        root = parent
    shown = calkit.latex.find_shown(
        os.path.relpath(os.path.abspath(tex_file), root), wdir=root
    )
    if shown:
        from calkit.provenance import (
            find_project_provenance_gaps,
            how_to_define_origin,
        )

        for gap in find_project_provenance_gaps(shown, wdir=root):
            msg = str(gap)
            how = (
                "give its URL, DOI, or Git repo in imported_from"
                if gap.unchecked
                else how_to_define_origin(gap.path)
            )
            warn(f"{msg[0].upper()}{msg[1:]}; {how}")
    if not os.path.isfile(os.path.join(pdf_dir, stem + ".pdf")):
        fdb_dir = aux_dir if aux_dir is not None else tex_dir
        fdb_fpath = os.path.join(fdb_dir, stem + ".fdb_latexmk")
        if os.path.isfile(fdb_fpath):
            if verbose:
                typer.echo(f"Removing {fdb_fpath} so latexmk will retry")
            os.remove(fdb_fpath)
    # Now formulate the command
    latexmk_cmd = ["latexmk", "-pdf", "-cd"]
    if latexmk_rc_path is not None:
        latexmk_cmd += ["-r", latexmk_rc_path]
    if not no_synctex:
        latexmk_cmd.append("-synctex=1")
    if not verbose:
        latexmk_cmd.append("-silent")
    if force:
        latexmk_cmd.append("-f")
    # latexmk runs with -cd, so its -outdir/-auxdir are relative to the .tex
    # file's directory; convert the (current-directory-relative) Calkit paths
    # into that frame.
    if output_dir is not None:
        latexmk_cmd.append(f"-outdir={rel_to_tex_dir(output_dir)}")
    if aux_dir is not None:
        latexmk_cmd.append(f"-auxdir={rel_to_tex_dir(aux_dir)}")
    latexmk_cmd.append("-interaction=nonstopmode")
    latexmk_cmd.append(
        "-usepretex=" + calkit.latex.NONSTOP_PRETEX + calkit.latex.PDF_PRETEX
    )
    # User pass-through args come last so they can override Calkit's defaults.
    latexmk_cmd += latexmk_args
    latexmk_cmd.append(tex_file)
    tex_env_vars = _tex_env_vars(calkit.latex.get_source_date_epoch(tex_file))
    log_dir = aux_dir or output_dir or tex_dir
    # A TeX Live environment gets the packages the document names before
    # compiling, since LaTeX stops at the first one missing
    texlive_env = _get_texlive_env(environment)
    if texlive_env is not None:
        tex_env_name, tex_env = texlive_env
        try:
            owners = env_texlive.add_document_packages(
                tex_env_name, tex_env, tex_file
            )
        except (ValueError, RuntimeError, OSError) as e:
            raise_error(f"Environment '{tex_env_name}': {e}")
        if owners:
            typer.echo(
                f"Added TeX Live packages to environment '{tex_env_name}': "
                + ", ".join(dict.fromkeys(owners.values()))
            )
    # A little early, for file systems that keep times coarsely
    started = time.time() - 2
    if _run_latexmk(
        latexmk_cmd,
        env_vars=tex_env_vars,
        log_path=os.path.join(log_dir, stem + ".log"),
        fdb_path=os.path.join(log_dir, stem + ".fdb_latexmk"),
        environment=environment,
        texlive_env=texlive_env,
        no_check=no_check,
        verbose=verbose,
    ):
        # -silent hides why, so show the errors LaTeX logged, from wherever
        # this build wrote its log, e.g., a latexmkrc's aux directory, which
        # can be anywhere in the project. The newest is this build's, unless
        # another stage built a document of the same name just after
        if not verbose:
            log_name = stem + ".log"
            in_project = os.path.isfile(os.path.join(root, "calkit.yaml"))
            log_paths = find_fresh_logs(
                root if in_project else tex_dir, log_name, started
            )
            default_log_path = os.path.join(log_dir, log_name)
            if (
                os.path.isfile(default_log_path)
                and os.path.getmtime(default_log_path) >= started
            ):
                log_paths.append(default_log_path)
            if log_paths:
                log_path = max(log_paths, key=os.path.getmtime)
                with open(log_path, encoding="utf-8", errors="replace") as f:
                    excerpt = calkit.latex.get_log_excerpt(f.read())
                if excerpt:
                    typer.echo(f"From {os.path.relpath(log_path)}:", err=True)
                    typer.echo("\n".join(excerpt), err=True)
        raise_error("latexmk failed")
    # A latexmkrc or a pass-through -outdir can put the PDF elsewhere, so
    # whichever this build wrote gets its ID
    pdf_fpaths = [os.path.join(pdf_dir, stem + ".pdf")] + glob.glob(
        os.path.join(tex_dir, "**", stem + ".pdf"), recursive=True
    )
    for pdf_fpath in dict.fromkeys(map(os.path.normpath, pdf_fpaths)):
        if (
            os.path.isfile(pdf_fpath)
            and os.path.getmtime(pdf_fpath) >= started
        ):
            calkit.latex.set_content_id(pdf_fpath)
    if not no_synctex:
        # A container build records its own paths, which reverse search in
        # a viewer can't open
        synctex_paths = [
            os.path.join(pdf_dir, stem + ext)
            for ext in (".synctex.gz", ".synctex")
        ]
        if latexmk_rc_path is not None and output_dir is None:
            # The rc can set $out_dir, which Calkit doesn't read
            synctex_paths += sorted(
                glob.glob(
                    os.path.join(tex_dir, "**", stem + ".synctex*"),
                    recursive=True,
                ),
                key=os.path.getmtime,
                reverse=True,
            )
        synctex_path = next(
            (p for p in synctex_paths if os.path.isfile(p)), None
        )
        if synctex_path is not None:
            calkit.latex.localize_synctex(synctex_path, tex_dir)


DIFF_TMP_DIR = calkit.latex.DIFF_TMP_DIR
# A verbatim input named by a macro parameter, e.g., \verbatiminput{#1.wcsum}
# in a \newcommand, which latexdiff dies trying to open. Breaking the line
# after the command reads the same to TeX, but not to latexdiff's pattern.
_VERBATIM_PARAM_RE = re.compile(
    r"(\\(?:verbatiminput\*?|lstinputlisting))"
    r"(?=\s*(?:\[[^\]\n]*\])?\s*\{[^}\n]*#[0-9])"
)
# latexdiff's figure markup makes its markers assignments, which can't
# come before anything that has to start a table row or cell
_ALIGN_MARKERS_RE = re.compile(
    rb"(?:\\DIF(?:add|del)(?:begin|end)(?:FL)?(?:\s|%[^\n]*\n)*)+"
    rb"(?=\\(?:hline|cline|multicolumn|multispan|omit|noalign|caption"
    rb"|toprule|midrule|bottomrule|cmidrule|specialrule|addlinespace|endhead"
    rb"|endfirsthead|endfoot|endlastfoot)(?![A-Za-z]))"
)
# latexdiff marking up the macro an \ifdefined tests for
_IFDEFINED_MARKUP_RE = re.compile(
    rb"\\ifdefined\s*\\DIF(add|del)(FL)?\{(\\[A-Za-z@]+)"
)
# A one-argument macro's definition, up to its body's opening brace
_ONE_ARG_MACRO_DEF_RE = re.compile(
    r"\\(?:(?:(?:re)?newcommand|providecommand)\*?\s*"
    r"(?:\{\s*\\([A-Za-z@]+)\s*\}|\\([A-Za-z@]+))\s*\[1\]"
    r"|def\s*\\([A-Za-z@]+)#1)\s*(?=\{)"
)
get_diff_path = calkit.latex.get_diff_path
_default_base_ref = calkit.latex.default_base_ref


@latex_app.command(name="diff")
def diff(
    tex_file: Annotated[str, typer.Argument(help="The .tex file to compare.")],
    from_ref: Annotated[
        str | None,
        typer.Option(
            "--from",
            help=(
                "Older revision, whose removed text is struck through. "
                "Defaults to the merge base with the default branch."
            ),
        ),
    ] = None,
    to_ref: Annotated[
        str | None,
        typer.Option(
            "--to",
            help=(
                "Newer revision, whose additions are marked. Defaults to "
                "the working tree."
            ),
        ),
    ] = None,
    environment: Annotated[
        str | None,
        typer.Option(
            "--env",
            "-e",
            help="Environment in which to run latexdiff and latexmk.",
        ),
    ] = None,
    output: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            help=(
                "Where to write the diff PDF. Defaults to a path under "
                ".calkit/latex-diffs, keeping it with the project's other "
                "derived files."
            ),
        ),
    ] = None,
    output_dir: Annotated[
        str | None,
        typer.Option(
            "--output-dir",
            help=(
                "Directory to write the diff into, keeping the document's "
                "own path inside it. Lets a pipeline name the location "
                "after the revisions as written while passing resolved "
                "commits to --from and --to."
            ),
        ),
    ] = None,
    latexmk_rc_path: Annotated[
        str | None,
        typer.Option(
            "--latexmk-rc",
            "-r",
            help=(
                "Path to a latexmkrc file to build the marked-up document with."
            ),
        ),
    ] = None,
    latexmk_args: Annotated[
        list[str],
        typer.Option(
            "--latexmk-arg",
            help=(
                "Extra argument to pass through to latexmk. Repeat the option "
                "to pass more than one."
            ),
        ),
    ] = [],
    latexdiff_args: Annotated[
        list[str],
        typer.Option(
            "--latexdiff-arg",
            help=(
                "Extra argument to pass through to latexdiff, e.g., "
                "'--type=CFONT'. Changed figures are shown old and new by "
                "default; pass '--graphics-markup=new-only' to show only the "
                "new. Repeat the option to pass more "
                "than one."
            ),
        ),
    ] = [],
    inputs: Annotated[
        list[str],
        typer.Option(
            "--input",
            help=(
                "File or directory the document reads. Anything in it "
                "tracked with DVC is fetched as it was at each revision. "
                "Defaults to the inputs detected in the document. Repeat "
                "the option to pass more than one."
            ),
        ),
    ] = [],
    revision_key: Annotated[
        str | None,
        typer.Option(
            "--revision-key",
            hidden=True,
            help=(
                "Set by the pipeline so a diff's stage reruns when either "
                "revision's inputs change. Not used by the command."
            ),
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help=(
                "Rebuild even if nothing the diff depends on has changed "
                "since it was last built."
            ),
        ),
    ] = False,
    keep_tex: Annotated[
        bool,
        typer.Option(
            "--keep-tex",
            help=(
                "Keep the old, new, and diff .tex files beside the diff "
                "PDF for inspection, e.g., "
                ".calkit/latex-diffs/v1/paper/main-old.tex."
            ),
        ),
    ] = False,
    filter_script: Annotated[
        str | None,
        typer.Option(
            "--filter-script",
            help=(
                "Python script to pipe the marked-up document through "
                "before it's built, e.g., to drop changes that don't change "
                "the rendered text. It reads the document on stdin and "
                "writes the result to stdout."
            ),
        ),
    ] = None,
    filter_env: Annotated[
        str | None,
        typer.Option(
            "--filter-env",
            help=(
                "Environment to run the filter script in. Defaults to "
                "Calkit's own Python."
            ),
        ),
    ] = None,
    filter_args: Annotated[
        list[str],
        typer.Option(
            "--filter-arg",
            help=(
                "Argument to pass to the filter script. Repeat the option "
                "to pass more than one."
            ),
        ),
    ] = [],
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            "--no-env-check",
            help="Don't check the environment is valid before running.",
        ),
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
) -> None:
    """Build a PDF showing what changed in a LaTeX document.

    Two revisions that turn out to be the same is a result rather than an
    error: the marked-up document comes out unmarked, which is what "this
    branch hasn't changed the paper" looks like. A pipeline shouldn't fail
    depending on which branch it runs from.

    Marks up one revision of a document against another with latexdiff, so
    additions and deletions are visible where they happen rather than as a
    list of files that changed. A `.dvc` pointer in a pull request says a
    paper was rebuilt; this says what it now reads.

    With the default `--to`, the newer side is the working tree, so the
    marked-up document is built with the current figures and bibliography
    and what's marked is what changed in the text.

    A revision's DVC-tracked inputs, e.g., figures and tables a pipeline
    generates, are fetched as they were at that revision, so each side of
    the comparison shows its own.
    """
    import calkit.resources

    def stage_path(stage: dict, path: str) -> str:
        """A stage's path in the project's frame rather than its wdir's."""
        return Path(
            os.path.normpath(os.path.join(stage.get("wdir") or "", path))
        ).as_posix()

    def find_latex_stage() -> tuple[str | None, dict | None]:
        """The pipeline stage that builds the document, if any."""
        ck_info = calkit.load_calkit_info()
        stages = (ck_info.get("pipeline") or {}).get("stages") or {}
        target = Path(os.path.normpath(tex_file)).as_posix()
        for name, stage in stages.items():
            if (
                isinstance(stage, dict)
                and stage.get("kind") == "latex"
                and stage_path(stage, stage.get("target_path") or "") == target
            ):
                return name, stage
        return None, None

    def stage_inputs(name: str, stage: dict) -> list[str]:
        """What a stage's diffs fetch at each revision.

        Its dependencies in the compiled pipeline, which include other
        stages' outputs it reads, found there since calkit.yaml only names
        the stages they come from.
        """
        from calkit.models.pipeline import LatexStage

        try:
            dvc_stage = calkit.ryaml.load(Path("dvc.yaml").read_text())[
                "stages"
            ][name]
            deps = [
                dep if isinstance(dep, str) else next(iter(dep))
                for dep in dvc_stage.get("deps") or []
            ]
        except Exception:
            deps = LatexStage.model_validate(stage | {"name": name}).dvc_deps
        skip = {tex_file, latexmk_rc_path}
        return [
            path
            for dep in deps
            if (path := stage_path(stage, dep)) not in skip
            and not path.startswith(".calkit/")
        ]

    def fetch_dvc_inputs(root: str, rev: str, paths: list[str]) -> list[str]:
        """Fetch the DVC-tracked content of ``paths`` at ``rev`` into ``root``.

        Through the project's cache, so only the first comparison against a
        revision downloads anything: reading a revision's files straight
        from a remote leaves nothing behind for the next one.

        Returns each fetched path with its hash, since that content changes
        the PDF without changing the marked-up source.
        """
        from concurrent.futures import ThreadPoolExecutor

        from dvc.exceptions import NotDvcRepoError
        from dvc.fs import DVCFileSystem

        import calkit.dvc

        def reason(e: BaseException) -> str:
            # DVC wraps a remote's own error, e.g., needing to log in, in
            # several layers that each say less
            while e.__cause__ is not None:
                e = e.__cause__
            return str(e)

        fetched: list[str] = []
        targets = list(dict.fromkeys(p.rstrip("/") for p in paths))
        try:
            dvc_repo = calkit.dvc.get_dvc_repo()
        except NotDvcRepoError:
            return fetched
        # The remotes configured now rather than then, since one added or
        # moved since a revision is where its data is
        default_remote = dvc_repo.config["core"].get("remote")
        remotes = (
            {
                "core": {"remote": default_remote},
                "remote": dict(dvc_repo.config.get("remote", {})),
            }
            if default_remote
            else None
        )
        fs = DVCFileSystem(url=".", rev=rev, config=remotes)
        found: list[str] = []
        failed: list[tuple[str, Exception]] = []
        for path in targets:
            try:
                found += list(fs.find(path))
            except FileNotFoundError:
                continue
            except Exception as e:
                failed.append((path, e))
        files = []
        for rpath in dict.fromkeys(found):
            md5 = (fs.info(rpath).get("dvc_info") or {}).get("md5")
            if md5:
                files.append((rpath, md5))
        # Into the project's cache, all at once, then copied from there. Via
        # a temporary directory, so an interrupted download can't leave a
        # truncated file in the cache under the name of its content.
        cache = dvc_repo.cache.local
        missing = [
            (rpath, md5)
            for rpath, md5 in files
            if not os.path.exists(cache.oid_to_path(md5))
        ]
        if missing:
            download_dir = os.path.join(os.path.dirname(root), "download")
            downloads = [
                os.path.join(download_dir, str(n)) for n in range(len(missing))
            ]
            os.makedirs(download_dir, exist_ok=True)

            def fetch_one(rpath: str, dest: str) -> None:
                # What fails here is fetched, or reported, one by one below
                try:
                    fs.get_file(rpath, dest)
                except Exception:
                    pass

            # A remote serves a file at a time, often slowly, so many at once
            with ThreadPoolExecutor(16) as pool:
                list(
                    pool.map(
                        fetch_one, [rpath for rpath, _ in missing], downloads
                    )
                )
            for (_, md5), download in zip(missing, downloads):
                if os.path.isfile(download):
                    cache_path = cache.oid_to_path(md5)
                    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
                    os.replace(download, cache_path)
            shutil.rmtree(download_dir, ignore_errors=True)
        for path, error in failed:
            # A directory whose listing is in neither the cache nor a
            # reachable remote can't be expanded, but the rest of the
            # comparison can still be built
            warn(
                f"Can't list {path} at {rev[:7]}, so the diff will be "
                f"missing it: {reason(error)}. Its data is in neither the "
                "local cache nor the DVC remote, so it was likely never "
                "pushed; push it from a machine that has it"
            )
        for rpath, md5 in files:
            fetched.append(f"{rpath} {md5}")
            dest = os.path.join(root, rpath)
            if os.path.exists(dest):
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                fs.get_file(rpath, dest)
            except Exception as e:
                warn(
                    f"Can't fetch {rpath} at {rev[:7]}, so the diff will be "
                    f"missing it: {reason(e)}"
                )
        return fetched

    def copy_uncached_outputs(
        root: str, rev: str, paths: list[str]
    ) -> list[str]:
        """Copy outputs DVC records but doesn't store from the working tree.

        An output with caching off, e.g., a copy another stage makes, has
        only its hash in ``dvc.lock``, so no revision's checkout can have
        it. The working tree's copy stands in when it's the same content.
        Returns each copied path with its hash.
        """
        try:
            lock = calkit.ryaml.load(repo.git.show(f"{rev}:dvc.lock")) or {}
        except Exception:
            return []
        prefixes = [p.rstrip("/") for p in paths]
        copied: list[str] = []
        for stage in (lock.get("stages") or {}).values():
            for out in stage.get("outs") or []:
                path, md5 = out.get("path"), out.get("md5")
                if not path or not md5 or str(md5).endswith(".dir"):
                    continue
                if not any(
                    path == p or path.startswith(p + "/") for p in prefixes
                ):
                    continue
                dest = os.path.join(root, path)
                if os.path.exists(dest) or not os.path.isfile(path):
                    continue
                if hashlib.md5(Path(path).read_bytes()).hexdigest() != md5:
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copy2(path, dest)
                copied.append(f"{path} {md5}")
        return copied

    def break_verbatim_params(root: str) -> None:
        """Break verbatim inputs named by macro parameters in a checkout.

        Done to the checked-out files directly rather than with latexdiff's
        --filter-script, which hands text to the script and reads it back
        with no encoding, mangling anything outside Latin-1, e.g., a curly
        apostrophe.
        """
        sources = [tex_file] + [
            path
            for path in calkit.latex.detect_inputs(tex_file, wdir=root)
            if Path(path).suffix in calkit.latex._SOURCE_EXTS
        ]
        for source in sources:
            source_path = Path(root, source)
            try:
                text = source_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            new_text = _VERBATIM_PARAM_RE.sub("\\1%\n", text)
            if new_text != text:
                source_path.write_text(new_text, encoding="utf-8")

    def expand_wrapper_macros(root: str) -> None:
        """Replace each use of a macro wrapping a block with its body.

        latexdiff reads a command's argument as one token, or with
        --append-textcmd as text, and neither survives an argument holding a
        table or a whole \\include: the block shows as deleted and re-added,
        or its table breaks. Expanded, what it wraps is compared like the
        rest of the document. Only one-argument macros used with an argument
        spanning lines are expanded, which inline macros rarely are.
        """

        def group_end(text: str, start: int) -> int | None:
            """Where the brace group opening at ``start`` ends."""
            depth = 0
            i = start
            while i < len(text):
                c = text[i]
                if c == "\\":
                    i += 2
                    continue
                if c == "%":
                    newline = text.find("\n", i)
                    if newline == -1:
                        return None
                    i = newline
                elif c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        return i + 1
                i += 1
            return None

        def in_comment(text: str, pos: int) -> bool:
            line = text[text.rfind("\n", 0, pos) + 1 : pos]
            return re.search(r"(?<!\\)%", line) is not None

        sources = [tex_file] + [
            path
            for path in calkit.latex.detect_inputs(tex_file, wdir=root)
            if Path(path).suffix in calkit.latex._SOURCE_EXTS
        ]
        texts: dict[Path, str] = {}
        for source in dict.fromkeys(sources):
            try:
                texts[Path(root, source)] = Path(root, source).read_text(
                    encoding="utf-8"
                )
            except (OSError, UnicodeDecodeError):
                continue
        bodies: dict[str, str] = {}
        for text in texts.values():
            for match in _ONE_ARG_MACRO_DEF_RE.finditer(text):
                if in_comment(text, match.start()):
                    continue
                end = group_end(text, match.end())
                if end is None:
                    continue
                body = text[match.end() + 1 : end - 1]
                if body.count("#1") == 1 and not re.search(r"#[2-9#]", body):
                    bodies[
                        match.group(1) or match.group(2) or match.group(3)
                    ] = body
        if not bodies:
            return
        use_re = re.compile(
            r"\\("
            + "|".join(map(re.escape, bodies))
            + r")(?![A-Za-z@])\s*(?=\{)"
        )
        expanded: set[str] = set()
        for source_path, text in texts.items():
            new_text = text
            # Again for a wrapper inside another's argument
            for _ in range(5):
                parts = []
                pos = 0
                for match in use_re.finditer(new_text):
                    if match.start() < pos or in_comment(
                        new_text, match.start()
                    ):
                        continue
                    end = group_end(new_text, match.end())
                    if end is None:
                        continue
                    arg = new_text[match.end() + 1 : end - 1]
                    if "\n" not in arg:
                        continue
                    body = bodies[match.group(1)]
                    # A group of its own would be one token to latexdiff
                    if "{#1}" in body:
                        body = body.replace(
                            "{#1}", "\\begingroup " + arg + "\\endgroup "
                        )
                    else:
                        body = body.replace("#1", arg)
                    parts += [new_text[pos : match.start()], body]
                    pos = end
                    expanded.add(match.group(1))
                if not parts:
                    break
                new_text = "".join(parts) + new_text[pos:]
            if new_text != text:
                source_path.write_text(new_text, encoding="utf-8")
        for name in sorted(expanded - expanded_names):
            typer.echo(
                f"Expanding \\{name} so latexdiff can mark up what it wraps"
            )
        expanded_names.update(expanded)

    def copy_working_sources(dest: str) -> None:
        """Copy the working tree's sources, so they can be prepared the way
        a checkout's are without touching the user's files."""
        exts = calkit.latex._SOURCE_EXTS | {".tikz", ".pgf"}
        doc_dir = Path(os.path.dirname(tex_file) or ".")
        found = [
            p.as_posix()
            for p in doc_dir.rglob("*")
            if p.suffix in exts
            and not any(part.startswith(".") for part in p.parts)
            and p.is_file()
        ]
        found += [
            path
            for path in calkit.latex.detect_inputs(tex_file)
            if Path(path).suffix in calkit.latex._SOURCE_EXTS
        ]
        for path in dict.fromkeys([tex_file] + found):
            if not os.path.isfile(path):
                continue
            target = os.path.join(dest, path)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(path, target)

    def default_inputs(root: str) -> list[str]:
        """What to fetch or note for a side when no inputs were given.

        Detection finds a file by its own name or pointer, but a file in a
        directory DVC tracks as a whole has only the directory's pointer,
        which can't say what's inside, so those directories beside the
        document are included whole. Neither finds another stage's output
        DVC doesn't cache, so the pipeline's inputs for the document are
        added too, as are the components the document includes.
        """
        doc_dir = Path(root, os.path.dirname(tex_file))
        pointed = [
            Path(os.path.relpath(p, root)).as_posix().removesuffix(".dvc")
            for p in sorted(doc_dir.rglob("*.dvc"))
            if p.is_file()
        ]
        detected = calkit.latex.detect_inputs(tex_file, wdir=root)
        # What the revision's own calkit.sty commands include, which the
        # stage may not depend on now, at each path TeX would try
        _, components = calkit.latex.read_ck_usage(
            os.path.join(root, tex_file)
        )
        included = [
            path
            for c in components
            for path in calkit.latex.component_candidates(c)[0]
        ]
        return detected + pointed + included + pipeline_inputs

    def point_changed_figures_at_base(base_root: str, head_root: str) -> None:
        """Make the older side's changed figures refer to its own copies.

        The marked-up document is built beside the newer side, where the
        older side's figure names find the newer figures. Left alone, a
        figure that changed would show as it is now on both sides, and
        latexdiff wouldn't mark it, since its name didn't change.
        """
        import filecmp

        tex_dir = os.path.dirname(tex_file)
        build_dir = os.path.join(head_root, tex_dir)
        graphic_re = re.compile(
            r"(\\includegraphics\*?\s*(?:\[[^\]]*\])*\s*\{)([^}#\\]+)(\})"
        )

        def repoint(match: re.Match[str]) -> str:
            name = match.group(2).strip()
            exts = calkit.latex._GRAPHICS_EXTS
            for candidate in [name] + [name + ext for ext in exts]:
                rel = os.path.normpath(os.path.join(tex_dir, candidate))
                base_path = os.path.join(base_root, rel)
                if not os.path.isfile(base_path):
                    continue
                head_path = os.path.join(head_root, rel)
                if os.path.isfile(head_path) and filecmp.cmp(
                    base_path, head_path, shallow=False
                ):
                    return match.group(0)
                new_name = Path(os.path.relpath(base_path, build_dir))
                return match.group(1) + new_name.as_posix() + match.group(3)
            return match.group(0)

        sources = [tex_file] + [
            path
            for path in calkit.latex.detect_inputs(tex_file, wdir=base_root)
            if Path(path).suffix in calkit.latex._SOURCE_EXTS
        ]
        for source in sources:
            source_path = Path(base_root, source)
            try:
                text = source_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            new_text = graphic_re.sub(repoint, text)
            if new_text != text:
                source_path.write_text(new_text, encoding="utf-8")

    # One spelling, e.g., without './' or Windows separators, since it's
    # joined onto each side's root and sliced back off
    tex_file = Path(os.path.normpath(tex_file)).as_posix()
    repo = calkit.git.get_repo()
    if repo.bare:
        raise_error("This is not a working Git repo")
    # Named for what was asked for, not what it resolved to: a merge base
    # is a different commit on every branch, and a directory per commit
    # would pile up for something nobody keeps
    from_label = from_ref if from_ref is not None else "default-branch"
    if from_ref is None:
        from_ref = _default_base_ref(repo)
    if to_ref is None and not os.path.isfile(tex_file):
        raise_error(f"{tex_file} does not exist")
    # A document the pipeline builds is diffed the way it's built, with its
    # stage's environment, settings, and inputs, unless told otherwise
    stage_name, stage = find_latex_stage()
    pipeline_inputs: list[str] = []
    if stage is not None:
        if environment is None:
            environment = stage.get("environment")
        if latexmk_rc_path is None and stage.get("latexmkrc_path"):
            latexmk_rc_path = stage_path(stage, stage["latexmkrc_path"])
        latexmk_args = latexmk_args or list(stage.get("latexmk_args") or [])
        latexdiff_args = latexdiff_args or list(
            stage.get("latexdiff_args") or []
        )
        pipeline_inputs = stage_inputs(str(stage_name), stage)
        diff_filter = stage.get("diff_filter")
        if filter_script is None and isinstance(diff_filter, dict):
            filter_script = stage_path(stage, diff_filter["script_path"])
            filter_env = diff_filter.get("environment")
            filter_args = list(diff_filter.get("args") or [])
    filter_cmd: list[str] | None = None
    if filter_script is not None:
        # Calkit's own interpreter unless told otherwise, since there may be
        # no python on the PATH, or not one with what the script needs
        if filter_env is None:
            filter_cmd = [sys.executable, filter_script]
        else:
            filter_cmd = (
                ["calkit", "xenv", "--name", filter_env]
                + (["--no-check"] if no_check else [])
                + ["--", "python", filter_script]
            )
        filter_cmd += filter_args
    if output is None:
        output = get_diff_path(
            tex_file,
            from_ref=from_label,
            to_ref=to_ref,
            output_dir=output_dir,
        )
    checkouts: dict[str, str] = {}
    shas: dict[str, str] = {}
    expanded_names: set[str] = set()
    # Per run, so diffs run at the same time, e.g., from the editor while
    # the pipeline runs, don't check out over each other
    run_dir = os.path.join(DIFF_TMP_DIR, str(os.getpid()))
    # A run that was killed leaves its checkouts behind, and its build
    # beside the working tree's document
    import psutil

    doc_dir = os.path.dirname(tex_file) or "."
    doc_dir_names = os.listdir(doc_dir) if os.path.isdir(doc_dir) else []
    aux_prefix = f"{calkit.latex.DIFF_AUX_DIRNAME}-"
    for name in doc_dir_names:
        pid_str = name.removeprefix(aux_prefix)
        if (
            pid_str == name
            or not pid_str.isdigit()
            or psutil.pid_exists(int(pid_str))
        ):
            continue
        shutil.rmtree(os.path.join(doc_dir, name), ignore_errors=True)
        # The marked-up document of whichever document it built, and only
        # beside its aux directory, so a file of the user's named like one
        # is left alone
        suffix = f"-diff-{pid_str}.tex"
        for other in doc_dir_names:
            if (
                other.endswith(suffix)
                and other.removesuffix(suffix) + ".tex" in doc_dir_names
            ):
                try:
                    os.remove(os.path.join(doc_dir, other))
                except OSError:
                    # E.g., on Windows, still open in a TeX the run left
                    pass
    if os.path.isdir(DIFF_TMP_DIR):
        for name in os.listdir(DIFF_TMP_DIR):
            if name.isdigit() and not psutil.pid_exists(int(name)):
                for side in ("base", "head"):
                    _remove_worktree(os.path.join(DIFF_TMP_DIR, name, side))
                shutil.rmtree(
                    os.path.join(DIFF_TMP_DIR, name), ignore_errors=True
                )
        subprocess.call(
            ["git", "worktree", "prune"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    working_copy = os.path.join(run_dir, "working")
    try:
        for name, ref in [("base", from_ref), ("head", to_ref)]:
            if ref is None:
                continue
            sha = calkit.git.resolve_ref(repo, ref)
            if sha is None:
                raise_error(f"Git ref '{ref}' was not found")
            shas[name] = sha
            # A worktree, not a temp directory: a document is rarely one
            # file, and \input needs the rest of them as they were then
            path = os.path.join(run_dir, name)
            _remove_worktree(path)
            # Writes the .gitignore that keeps everything below it out of
            # version control
            calkit.ensure_local_dir()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            typer.echo(f"Checking out {ref} to compare")
            try:
                repo.git.worktree("add", "--detach", path, sha)
            except Exception as e:
                raise_error(f"Failed to check out {ref}: {e}")
            checkouts[name] = path
        sides = {}
        for name, ref in [("base", from_ref), ("head", to_ref)]:
            side = (
                tex_file
                if ref is None
                else os.path.join(checkouts[name], tex_file)
            )
            if not os.path.isfile(side):
                raise_error(f"{tex_file} does not exist at {ref}")
            # POSIX, since latexdiff may run in a Linux container
            sides[name] = Path(side).as_posix()
        # The working tree already has its DVC-tracked files, if pulled
        head_root = checkouts.get("head", ".")
        context: list[str] = []
        for name, root in checkouts.items():
            paths = inputs or default_inputs(root)
            context += fetch_dvc_inputs(root, rev=shas[name], paths=paths)
            context += copy_uncached_outputs(root, rev=shas[name], paths=paths)
        if "head" not in checkouts:
            # The working tree has no revision to name its files by, so
            # note what's there instead
            for path in inputs or default_inputs("."):
                if os.path.isfile(path):
                    files = [Path(path)]
                else:
                    files = sorted(
                        p for p in Path(path).rglob("*") if p.is_file()
                    )
                for file_path in files:
                    stat = file_path.stat()
                    context.append(
                        f"{file_path.as_posix()} {stat.st_size} "
                        f"{stat.st_mtime_ns}"
                    )
        prepared = list(checkouts.values())
        if "head" not in checkouts:
            shutil.rmtree(working_copy, ignore_errors=True)
            copy_working_sources(working_copy)
            sides["head"] = Path(working_copy, tex_file).as_posix()
            prepared.append(working_copy)
        for root in prepared:
            break_verbatim_params(root)
            expand_wrapper_macros(root)
            # Each side's own values, figures, and tables, read from its
            # revision, or the working tree for its copy of the sources
            calkit.latex.expand_ck_components(
                root, "." if root == working_copy else root, tex_file
            )
        # \cknum in the marked-up document needs calkit.sty beside it
        build_style = os.path.join(
            head_root, os.path.dirname(tex_file), calkit.latex.STYLE_FNAME
        )
        if not os.path.isfile(build_style):
            with open(build_style, "w", encoding="utf-8") as f:
                f.write(
                    calkit.resources.read_text(
                        "latex", calkit.latex.STYLE_FNAME
                    )
                )
        point_changed_figures_at_base(checkouts["base"], head_root)
        _build_diff(
            base_tex_fpath=sides["base"],
            head_tex_fpath=sides["head"],
            tex_file_fpath=tex_file,
            head_root=head_root,
            output=output,
            environment=environment,
            latexmk_rc_path=latexmk_rc_path,
            latexmk_args=latexmk_args,
            latexdiff_args=latexdiff_args,
            context=context,
            no_check=no_check,
            keep_tex=keep_tex,
            filter_cmd=filter_cmd,
            force=force,
            verbose=verbose,
        )
    finally:
        for path in checkouts.values():
            _remove_worktree(path)
        shutil.rmtree(run_dir, ignore_errors=True)


def _marked_up_digest(marked_up: bytes, context: list[str] = []) -> str:
    """Hash a marked-up document by what actually determines the PDF.

    latexdiff writes the two inputs' paths and modification times into a
    header comment, and the older side is a fresh checkout every time, so
    hashing the file as-is would say "changed" on every run when nothing
    had. Those lines are comments; the PDF doesn't depend on them.

    ``context`` is anything else the PDF depends on, e.g., the hashes of
    DVC-tracked figures and the options it's built with.
    """
    kept = [
        line
        for line in marked_up.splitlines(keepends=True)
        if not line.startswith((b"%DIF DEL ", b"%DIF ADD "))
    ]
    kept += [f"{item}\n".encode() for item in context]
    return hashlib.sha256(b"".join(kept)).hexdigest()


def _read(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _remove_worktree(path: str) -> None:
    if os.path.exists(path):
        subprocess.call(
            ["git", "worktree", "remove", "--force", path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        shutil.rmtree(path, ignore_errors=True)


def _build_diff(
    base_tex_fpath: str,
    head_tex_fpath: str,
    tex_file_fpath: str,
    head_root: str,
    output: str,
    environment: str | None,
    latexmk_rc_path: str | None,
    latexmk_args: list[str],
    latexdiff_args: list[str],
    context: list[str],
    no_check: bool,
    keep_tex: bool,
    force: bool,
    verbose: bool,
    filter_cmd: list[str] | None = None,
) -> None:
    """Mark up one document against another and build the result.

    base_tex_fpath is the older revision's document, head_tex_fpath the
    newer revision's, and tex_file_fpath the document as named on the
    command line. head_root is where the newer side lives: a checkout,
    or the working tree, beside which the marked-up document is built
    so its relative inputs resolve.
    """
    # Built beside the newer side, so \graphicspath, \bibliography, and
    # relative \includegraphics resolve the way they do for the real thing,
    # against that revision's own files
    tex_dir = os.path.dirname(tex_file_fpath) or "."
    build_dir = os.path.normpath(os.path.join(head_root, tex_dir))
    stem = Path(tex_file_fpath).stem
    job = f"{stem}-diff"
    aux_name = calkit.latex.DIFF_AUX_DIRNAME
    # Beside the working tree's document, named for this run, so neither a
    # file of the user's nor another diff built there at the same time is
    # overwritten
    if os.path.abspath(head_root) == os.path.abspath("."):
        job += f"-{os.getpid()}"
        aux_name += f"-{os.getpid()}"
    diff_tex_fpath = os.path.join(build_dir, f"{job}.tex")
    # Where --keep-tex leaves its copies: beside the diff PDF, since a
    # checkout is removed afterwards. The old and new files are what
    # latexdiff saw, after verbatim fixes and figure repointing, so a
    # --flatten or macro expansion failure can be inspected.
    kept_stem = os.path.splitext(output)[0]
    kept_diff_fpath = f"{kept_stem}-diff.tex"
    kept_log_fpath = f"{kept_stem}-diff.log"
    kept_old_fpath = f"{kept_stem}-old.tex"
    kept_new_fpath = f"{kept_stem}-new.tex"
    marked_up: bytes | None = None
    aux_dir = os.path.join(build_dir, aux_name)
    try:
        # The newer side's copy, which is what the document was built with
        # at that revision
        rc_path = None
        rc_hash = None
        if latexmk_rc_path is not None:
            rc_path = os.path.join(head_root, latexmk_rc_path)
            if not os.path.isfile(rc_path):
                rc_path = latexmk_rc_path
            rc_path = Path(os.path.normpath(rc_path)).as_posix()
            if os.path.isfile(rc_path):
                rc_hash = hashlib.sha256(
                    Path(rc_path).read_bytes()
                ).hexdigest()
        # Paths into this run's checkouts name the run, which says nothing
        # about the PDF
        run_prefix = Path(DIFF_TMP_DIR, str(os.getpid())).as_posix()
        stable_prefix = Path(DIFF_TMP_DIR, "run").as_posix()
        build_context = [
            item.replace(run_prefix, stable_prefix)
            for item in context
            + [f"latexmkrc {rc_path} {rc_hash}"]
            + latexmk_args
        ]
        # Everything the diff is made from, checked before latexdiff, which
        # takes a minute or more on a long document, so asking for one
        # that's already built returns straight away
        inputs = hashlib.sha256(calkit.__version__.encode())
        for item in build_context + latexdiff_args + (filter_cmd or []):
            inputs.update(f"{item}\n".encode())
            if item != sys.executable and os.path.isfile(item):
                inputs.update(Path(item).read_bytes())
        for n, side in enumerate((base_tex_fpath, head_tex_fpath)):
            side_root = side[: -len(tex_file_fpath)] or "."
            sources = [tex_file_fpath] + [
                path
                for path in calkit.latex.detect_inputs(
                    tex_file_fpath, wdir=side_root
                )
                if Path(path).suffix in calkit.latex._SOURCE_EXTS
            ]
            for source in sources:
                try:
                    text = Path(side_root, source).read_bytes()
                except OSError:
                    continue
                text = text.replace(
                    run_prefix.encode(), stable_prefix.encode()
                )
                inputs.update(f"{n} {source}\n".encode() + text)
        inputs_digest = inputs.hexdigest()
        state_path = calkit.latex.diff_state_path(output)
        inputs_state_path = f"{state_path}.inputs"
        # Not when the marked-up document is to be kept, since only
        # latexdiff makes it
        if (
            not force
            and not keep_tex
            and os.path.isfile(output)
            and _read(inputs_state_path) == inputs_digest
        ):
            typer.echo(f"{output} is up to date")
            return
        # --flatten pulls \input and \include files into one document on
        # each side, so a multi-file paper compares as a whole
        latexdiff_cmd = ["latexdiff", "--flatten", "--encoding=utf8"]
        # Each side has its own revision's figures, so a changed one is
        # shown both ways rather than only as it is now, unless the user
        # chose otherwise
        if not any(a.startswith("--graphics-markup") for a in latexdiff_args):
            latexdiff_cmd.append("--graphics-markup=both")
        # A value from calkit.sty is marked like text, so a changed one shows
        # struck out beside its new value, rather than only as it is now
        latexdiff_cmd.append("--append-safecmd=cknum")
        # User pass-through args come last so they can override Calkit's
        # defaults
        latexdiff_cmd += latexdiff_args + [base_tex_fpath, head_tex_fpath]
        # Without an environment or a system latexdiff, Calkit's TeX Live
        default_tex = (
            _get_texlive_env(None, dep="latexdiff")
            if environment is None
            else None
        )
        latexdiff_env = None
        if default_tex is not None:
            from calkit.environments import texlive as env_texlive

            try:
                view_dir = env_texlive.check(*default_tex, verbose=verbose)
            except (ValueError, RuntimeError, OSError) as e:
                raise_error(f"TeX Live: {e}")
            latexdiff_env = env_texlive.get_run_env_vars(view_dir)
            cmd = env_texlive.get_run_cmd(latexdiff_cmd, latexdiff_env)
        else:
            cmd = _tex_cmd(
                latexdiff_cmd,
                environment=environment,
                no_check=no_check,
                verbose=verbose,
                dep="latexdiff",
            )
        typer.echo("Marking up the document with latexdiff")
        try:
            # No stdin, so an environment's container isn't given a TTY,
            # which would merge latexdiff's warnings into the document
            # Its warnings are mostly about markup it chose not to make, so
            # they're only shown when asked for or when it fails
            marked_up = subprocess.check_output(
                cmd,
                env=latexdiff_env,
                stdin=subprocess.DEVNULL,
                stderr=None if verbose else subprocess.PIPE,
            )
        except FileNotFoundError:
            raise_error(
                "latexdiff was not found; it ships with TeX Live, so a "
                "minimal install may not have it"
            )
        except subprocess.CalledProcessError as e:
            if e.stderr:
                typer.echo(e.stderr.decode(errors="replace"), err=True)
            raise_error(f"latexdiff failed with exit status {e.returncode}")
        # They only switch how figures are marked, so dropping them is safe
        marked_up = _ALIGN_MARKERS_RE.sub(b"", marked_up)
        # latexdiff takes the macro \ifdefined tests for as text, which
        # makes the test always pass
        marked_up = _IFDEFINED_MARKUP_RE.sub(
            rb"\\ifdefined\3\\DIF\1\2{", marked_up
        )
        if filter_cmd is not None:
            typer.echo("Filtering the marked-up document")
            try:
                marked_up = subprocess.run(
                    filter_cmd,
                    input=marked_up,
                    stdout=subprocess.PIPE,
                    check=True,
                ).stdout
            except subprocess.CalledProcessError as e:
                raise_error(
                    f"Diff filter failed with exit status {e.returncode}"
                )
        # The PDF is a function of this marked-up source and how it's built,
        # so if neither has changed there's nothing to build. Worth checking
        # because the common case produces nothing at all: on the default
        # branch the merge base is usually HEAD, so the comparison is empty,
        # and latexmk is the expensive half of this.
        digest = _marked_up_digest(
            marked_up.replace(run_prefix.encode(), stable_prefix.encode()),
            context=build_context,
        )
        if (
            not force
            and os.path.isfile(output)
            and _read(state_path) == digest
        ):
            Path(inputs_state_path).write_text(inputs_digest)
            typer.echo(f"{output} is up to date")
            return
        Path(diff_tex_fpath).write_bytes(marked_up)
        # From scratch, since one a failed build left beside the working
        # tree's document can be corrupt, and every build is of a new
        # document anyway
        shutil.rmtree(aux_dir, ignore_errors=True)
        os.makedirs(aux_dir)
        rel_aux = aux_name
        latexmk_cmd = ["latexmk"]
        # First, since latexmk reads an rc file where it appears, so the
        # directories below override any the rc file sets
        if rc_path is not None:
            latexmk_cmd += ["-r", rc_path]
        # Through errors, since a diff that's mostly right is more use to
        # a reader than none, and what went wrong is reported below
        latexmk_cmd += [
            "-pdf",
            "-cd",
            "-f",
            "-interaction=nonstopmode",
            f"-auxdir={rel_aux}",
            f"-outdir={rel_aux}",
            "-usepretex="
            + calkit.latex.NONSTOP_PRETEX
            + calkit.latex.PDF_PRETEX,
        ]
        if not verbose:
            latexmk_cmd.append("-silent")
        # User pass-through args come last so they can override Calkit's
        # defaults
        latexmk_cmd += latexmk_args
        latexmk_cmd.append(Path(diff_tex_fpath).as_posix())
        tex_env_vars = _tex_env_vars(
            calkit.latex.get_source_date_epoch(tex_file_fpath)
        )
        typer.echo("Building the marked-up document")
        built = os.path.join(aux_dir, f"{job}.pdf")
        try:
            status = _run_latexmk(
                latexmk_cmd,
                env_vars=tex_env_vars,
                log_path=os.path.join(aux_dir, f"{job}.log"),
                fdb_path=os.path.join(aux_dir, f"{job}.fdb_latexmk"),
                environment=environment,
                texlive_env=_get_texlive_env(environment),
                no_check=no_check,
                verbose=verbose,
                # The log's errors are shown if it fails, and a document
                # with glossaries and a bibliography says a lot otherwise
                quiet=not verbose,
            )
            if status:
                raise subprocess.CalledProcessError(status, latexmk_cmd)
        except subprocess.CalledProcessError as e:
            # -silent hides why, so show the errors LaTeX logged
            log_path = Path(aux_dir, f"{job}.log")
            try:
                log = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                log = ""
            excerpt = calkit.latex.get_log_excerpt(log)
            # Not the aux directory's, which is removed afterwards
            if excerpt:
                typer.echo(
                    f"From {kept_log_fpath}:" if keep_tex else "From the log:",
                    err=True,
                )
                typer.echo("\n".join(excerpt), err=True)
            inspect = "" if keep_tex else "; rerun with --keep-tex to inspect"
            if not os.path.isfile(built):
                raise_error(
                    "latexmk failed on the diff document with exit code "
                    f"{e.returncode}{inspect}"
                )
            # An error the document itself has when built from scratch,
            # e.g., one a kept aux directory hides, should be fixed there
            warn(
                "The diff PDF was built despite the LaTeX errors above, so "
                "parts of it may be wrong. Check whether the document "
                "itself builds cleanly from an empty aux directory"
                f"{inspect}",
                err=True,
            )
        if not os.path.isfile(built):
            raise_error("latexmk did not produce a PDF")
        calkit.latex.set_content_id(built)
        os.makedirs(os.path.dirname(output) or ".", exist_ok=True)
        shutil.move(built, output)
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        Path(state_path).write_text(digest)
        Path(inputs_state_path).write_text(inputs_digest)
        typer.echo(f"Wrote {output}")
    finally:
        if keep_tex:
            os.makedirs(os.path.dirname(output) or ".", exist_ok=True)
            if marked_up is not None:
                Path(kept_diff_fpath).write_bytes(marked_up)
            built_log_path = os.path.join(aux_dir, f"{job}.log")
            if os.path.isfile(built_log_path):
                shutil.copy(built_log_path, kept_log_fpath)
            for src, kept_fpath in (
                (base_tex_fpath, kept_old_fpath),
                (head_tex_fpath, kept_new_fpath),
            ):
                if os.path.isfile(src):
                    shutil.copy(src, kept_fpath)
            for kept_fpath in (
                kept_old_fpath,
                kept_new_fpath,
                kept_diff_fpath,
                kept_log_fpath,
            ):
                if os.path.isfile(kept_fpath):
                    typer.echo(f"Kept {kept_fpath} for inspection")
        if os.path.isfile(diff_tex_fpath):
            os.remove(diff_tex_fpath)
        # A checkout is removed afterwards, but the working tree's document
        # directory is the user's, so nothing is left behind in it, even
        # when the build fails
        if os.path.abspath(head_root) == os.path.abspath("."):
            shutil.rmtree(aux_dir, ignore_errors=True)


@latex_app.command(name="to-arxiv")
def to_arxiv(
    target_folder: Annotated[
        str, typer.Argument(help="The folder to include in the arxiv upload.")
    ],
    tex_file: Annotated[
        str, typer.Argument(help="The main .tex file for the arxiv upload.")
    ],
    collapse: Annotated[
        bool,
        typer.Option(
            "--collapse",
            help=(
                "Whether to collapse subfolders so all files are at the zip's root. "
                "This option is required for Elsevier zip uploads."
            ),
        ),
    ] = False,
) -> None:
    """Export zip folder for arxiv upload."""
    import sysconfig

    scripts_dir = Path(sysconfig.get_path("scripts"))
    cli_path = scripts_dir / "latex2arxiv"
    output_folder = (Path(target_folder) / tex_file).as_posix() + "_arxiv.zip"
    # create command
    cmd = [
                cli_path.as_posix(),
                target_folder,
                output_folder,
                "--main",
                tex_file,
                "--flatten",
            ]
    if collapse:
        cmd += ["--collapse"]
    
    # latex2arxiv requires .gls files at root, so copy them
    copied = []
    for gls_file in Path(target_folder).rglob("*.gls"):
        if gls_file.stat().st_size == 0:
            # empty files will get deleted, add a comment to avoid that
            gls_file.write_text("%\n", encoding="utf-8")
        if gls_file.parent == Path(target_folder):
            continue  # Already at root
        destination = Path(target_folder) / gls_file.name
        shutil.copy2(gls_file, destination)
        copied.append(destination)
    try:
        subprocess.run(cmd, check=True)
    finally:
        # Clean up the copied .gls files
        for gls_file in copied:
            gls_file.unlink(missing_ok=True)


@latex_app.command(name="to-docx")
def to_docx(
    pdf_path: Annotated[str, typer.Argument(help="Compiled PDF to export.")],
    source: Annotated[
        str | None,
        typer.Option(
            "--source",
            help=(
                "Main .tex file. Defaults to the pipeline stage's target, "
                "else the .tex next to the PDF."
            ),
        ),
    ] = None,
    output: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            help="Where to write the .docx. Defaults to <pdf>-for-review.docx.",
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
    engine: Annotated[
        str | None,
        typer.Option(
            "--engine",
            help=(
                "What makes the Word copy: 'word', which imports the "
                "compiled PDF so the copy looks like it, 'libreoffice', "
                "which converts the source with TeX4ht's make4ht and then "
                "LibreOffice, or 'pandoc', experimental, which converts the "
                "source with Pandoc, with numbers and citations from the "
                "build. Defaults to Word where it's installed."
            ),
        ),
    ] = None,
    log: Annotated[
        bool,
        typer.Option(
            "--log",
            "-l",
            help=(
                "Also keep the export record in the project, under "
                ".calkit/latex/docx-exports, rather than only on this "
                "machine."
            ),
        ),
    ] = False,
) -> None:
    """Export a Word copy of a LaTeX document for review.

    Uses Word's own PDF import where Word is installed, so the copy looks
    like the PDF, else TeX4ht and LibreOffice. Then records inside the file
    which source line each paragraph came from and the text as sent, so
    ``merge-docx`` can bring edits and comments back.
    """
    import datetime
    import sys
    import uuid
    from typing import Any

    import calkit.docx
    import calkit.git
    import calkit.office
    import calkit.pipeline
    from calkit.models.docx import LatexDocxExport
    from calkit.models.pipeline import LatexStage

    def restore_formulas(
        doc: calkit.docx.Document, blks: list[calkit.latex.Block]
    ) -> None:
        # A chemical formula, e.g., \ce{C3H8}, that Word's import drew
        # partly as a picture, e.g., its subscripts, goes back as text
        # formatted from the source
        from xml.etree import ElementTree as ET

        w_r = calkit.docx._tag(calkit.docx.W, "r")
        w_t = calkit.docx._tag(calkit.docx.W, "t")
        w_rpr = calkit.docx._tag(calkit.docx.W, "rPr")
        w_vert = calkit.docx._tag(calkit.docx.W, "vertAlign")
        by_name = {
            calkit.latex.make_bookmark_name(b.path, b.lineno): b for b in blks
        }
        for p in doc.paragraphs:
            # Without a numbered piece's suffix, e.g., ck_ab12_7_2
            name = "_".join((p.bookmark or "").split("_")[:3])
            fblk = by_name.get(name)
            if fblk is None or p.element is None:
                continue
            src = calkit.latex._strip_comments_joined(
                "\n".join(ln.text for ln in fblk.lines)
            )
            for fm in re.finditer(r"\\ce\s*\{((?:[^{}]|\{[^{}]*\})*)\}", src):
                text = doc.linear_text(p.element)
                if "\ufffc" not in text:
                    break
                formula = fm.group(1)
                shown = calkit.latex.detex(f"\\ce{{{formula}}}")
                before = calkit.latex.keep_letters_and_digits(
                    calkit.latex.detex(src[: fm.start()])
                )[-12:]
                # The formula with some of it as the picture, after the
                # prose before it
                spot = None
                for i in range(len(shown) + 1):
                    for j in range(i, len(shown) + 1):
                        pattern = (
                            re.escape(shown[:i])
                            + r"\s*\ufffc\s*"
                            + re.escape(shown[j:])
                        )
                        for sm in re.finditer(pattern, text):
                            if calkit.latex.keep_letters_and_digits(
                                text[: sm.start()]
                            ).endswith(before):
                                spot = sm
                                break
                        if spot:
                            break
                    if spot:
                        break
                if spot is None:
                    continue
                # Its runs, as the text before it is set, with numbers
                # after a symbol lowered and charges raised
                pieces: list[tuple[str, str | None]] = []
                k = 0
                while k < len(formula):
                    ch = formula[k]
                    if ch in "^_" and k + 1 < len(formula):
                        if formula[k + 1] == "{":
                            close = formula.find("}", k + 2)
                            close = len(formula) if close < 0 else close
                            arg, k = formula[k + 2 : close], close + 1
                        else:
                            arg, k = formula[k + 1], k + 2
                        pieces.append(
                            (
                                arg,
                                "superscript" if ch == "^" else "subscript",
                            )
                        )
                        continue
                    if (
                        ch.isdigit()
                        and k
                        and (
                            formula[k - 1].isalpha() or formula[k - 1] in ")]"
                        )
                    ):
                        end = k
                        while end < len(formula) and formula[end].isdigit():
                            end += 1
                        pieces.append((formula[k:end], "subscript"))
                        k = end
                        continue
                    if (
                        ch in "+-"
                        and k
                        and formula[k - 1] not in " "
                        and (k + 1 == len(formula) or formula[k + 1] == " ")
                    ):
                        pieces.append((ch, "superscript"))
                        k += 1
                        continue
                    pieces.append((ch, None))
                    k += 1
                prior = [
                    r for r in p.element.iter(w_r) if r.find(w_t) is not None
                ]
                offset = len(text[: spot.start()])
                style = None
                pos = 0
                for r in prior:
                    pos += len(doc._run_text(r))
                    if pos >= offset:
                        style = r.find(w_rpr)
                        break
                runs: list[tuple[str, str | None]] = []
                for chunk, vert in pieces:
                    if runs and runs[-1][1] == vert:
                        runs[-1] = (runs[-1][0] + chunk, vert)
                    else:
                        runs.append((chunk, vert))
                elements = []
                for chunk, vert in runs:
                    run = ET.Element(w_r)
                    if style is not None:
                        rpr = deepcopy(style)
                        for old in rpr.findall(w_vert):
                            rpr.remove(old)
                        run.append(rpr)
                    if vert is not None:
                        has_rpr = run.find(w_rpr)
                        rpr = (
                            has_rpr
                            if has_rpr is not None
                            else ET.SubElement(run, w_rpr)
                        )
                        v = ET.Element(w_vert)
                        v.set(calkit.docx._tag(calkit.docx.W, "val"), vert)
                        # In schema order, before what follows it
                        later = {
                            calkit.docx._tag(calkit.docx.W, n)
                            for n in (
                                "rtl",
                                "cs",
                                "em",
                                "lang",
                                "eastAsianLayout",
                                "specVanish",
                                "oMath",
                            )
                        }
                        rpr.insert(
                            next(
                                (
                                    i
                                    for i, c in enumerate(rpr)
                                    if c.tag in later
                                ),
                                len(rpr),
                            ),
                            v,
                        )
                    t = ET.SubElement(run, w_t)
                    t.text = chunk
                    t.set(calkit.docx.XML_SPACE, "preserve")
                    elements.append(run)
                if elements and doc.replace_range(
                    p.element, spot.start(), spot.end(), elements[0]
                ):
                    at = list(p.element).index(elements[0])
                    for k, run in enumerate(elements[1:], 1):
                        p.element.insert(at + k, run)
                    doc._parents = {c: q for q in doc.doc.iter() for c in q}

    def rebuild_tables(
        doc: calkit.docx.Document,
        paras: list[calkit.docx.Paragraph],
        matched: list[calkit.latex.Block | None],
        table_blks: list[calkit.latex.Block],
        preamble: str,
    ) -> tuple[dict[Any, calkit.latex.Block | None], set[int]]:
        # Word's tables replaced by ones converted from the source, giving
        # the block each paragraph is anchored to after and the ids of the
        # blocks whose tables were replaced
        rebuilt: set[int] = set()
        from collections import Counter
        from xml.etree import ElementTree as ET

        w_body = doc.doc.find(calkit.docx._tag(calkit.docx.W, "body"))
        assert w_body is not None
        w_p = calkit.docx._tag(calkit.docx.W, "p")
        w_tbl = calkit.docx._tag(calkit.docx.W, "tbl")
        w_ppr = calkit.docx._tag(calkit.docx.W, "pPr")
        w_sect_tag = calkit.docx._tag(calkit.docx.W, "sectPr")
        w_sect = f"{w_ppr}/{w_sect_tag}"
        block_of = {p.element: b for p, b in zip(paras, matched)}

        def top_of(el: Any) -> Any:
            while doc._parents.get(el) is not w_body:
                el = doc._parents[el]
            return el

        def number(el: Any, attr: str, default: int) -> int:
            value = el.get(attr) if el is not None else None
            try:
                return int(float(value)) if value else default
            except ValueError:
                return default

        def is_prose(q: Any, blk: calkit.latex.Block) -> bool:
            # Anchored elsewhere, and more than a cell's few words, which
            # can match, e.g., a caption by chance
            return (
                block_of.get(q) not in (None, blk)
                and len(doc.linear_text(q).split()) >= 4
            )

        def tokens(text: str) -> list[str]:
            return re.findall(
                r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+(?:\.\d+)?", text
            )

        # Each table's Word table to replace, and the width of the text
        # where it is, as its section sets it
        anchors: list[Any] = []
        widths: list[int] = []
        sizes: list[int | None] = []
        for blk in table_blks:
            mine = Counter(
                top_of(p.element)
                for p, b in zip(paras, matched)
                if b is blk and p.element is not None
            )
            anchor = mine.most_common(1)[0][0] if mine else None
            others = (
                [q for q in anchor.iter(w_p) if is_prose(q, blk)]
                if anchor is not None
                else []
            )
            if (
                anchor is None
                or anchor.tag != w_tbl
                or 3 * len(others) > mine[anchor]
            ):
                anchors.append(None)
                widths.append(0)
                sizes.append(None)
                continue
            anchors.append(anchor)
            # In the size the PDF has it, as most of Word's runs in it are
            sz = Counter(
                el.get(calkit.docx._tag(calkit.docx.W, "val"))
                for el in anchor.iter(calkit.docx._tag(calkit.docx.W, "sz"))
            ).most_common(1)
            sizes.append(
                int(sz[0][0]) if sz and (sz[0][0] or "").isdigit() else None
            )
            children = list(w_body)
            sect = next(
                (
                    c if c.tag == w_sect_tag else c.find(w_sect)
                    for c in children[children.index(anchor) :]
                    if c.tag == w_sect_tag or c.find(w_sect) is not None
                ),
                None,
            )
            width = 9360
            if sect is not None:
                size = sect.find(calkit.docx._tag(calkit.docx.W, "pgSz"))
                margin = sect.find(calkit.docx._tag(calkit.docx.W, "pgMar"))
                columns = sect.find(calkit.docx._tag(calkit.docx.W, "cols"))
                w_attr = calkit.docx._tag(calkit.docx.W, "w")
                n_cols = number(
                    columns, calkit.docx._tag(calkit.docx.W, "num"), 1
                )
                width = (
                    number(size, w_attr, 12240)
                    - number(
                        margin, calkit.docx._tag(calkit.docx.W, "left"), 1440
                    )
                    - number(
                        margin, calkit.docx._tag(calkit.docx.W, "right"), 1440
                    )
                    - (n_cols - 1)
                    * number(
                        columns, calkit.docx._tag(calkit.docx.W, "space"), 720
                    )
                ) // max(1, n_cols)
            widths.append(width)
        tables = calkit.docx.latex_to_tables(
            [
                "\n".join(ln.text for ln in b.lines) if a is not None else ""
                for b, a in zip(table_blks, anchors)
            ],
            preamble,
            widths,
            sizes,
        )
        for blk, table, anchor in zip(table_blks, tables, anchors):
            if table is None or anchor is None:
                continue
            # Beside it, what's anchored to the table or reads only as its
            # words, e.g., "Error Rate" from a header row
            words = set(tokens(calkit.latex.detex(blk.text)))
            children = list(w_body)
            at = children.index(anchor)
            going = [anchor]
            for step in (-1, 1):
                k = at + step
                while 0 <= k < len(children):
                    unit = children[k]
                    # Its text runs, since a rule Word drew as a picture
                    # can sit in the same paragraph
                    text = "".join(
                        t.text or ""
                        for t in unit.iter(
                            calkit.docx._tag(calkit.docx.W, "t")
                        )
                    )
                    if unit.tag != w_p or unit.find(w_sect) is not None:
                        break
                    held = block_of.get(unit)
                    if not (
                        held is blk
                        or (
                            held is None
                            and tokens(text)
                            and set(tokens(text)) <= words
                        )
                    ):
                        break
                    going.append(unit)
                    k += step
            # Anchored prose inside Word's table moves out of it, before the
            # table if it came first
            inside = list(anchor.iter(w_p))
            first_mine = next(
                (i for i, q in enumerate(inside) if block_of.get(q) is blk), 0
            )
            moved = [
                (i > first_mine, q)
                for i, q in enumerate(inside)
                if is_prose(q, blk)
            ]
            for _, q in moved:
                doc._parents[q].remove(q)
            at = list(w_body).index(anchor)
            pieces = (
                [q for after, q in moved if not after]
                + [table]
                + [q for after, q in moved if after]
            )
            for k, piece in enumerate(pieces):
                w_body.insert(at + k, piece)
            for unit in going:
                w_body.remove(unit)
            # Set off from the text after, as LaTeX sets a table
            children = list(w_body)
            after_tbl = children[children.index(table) + 1 :][:1]
            if after_tbl and after_tbl[0].tag == w_p:
                ppr = after_tbl[0].find(w_ppr)
                if ppr is None:
                    ppr = ET.Element(w_ppr)
                    after_tbl[0].insert(0, ppr)
                spacing = ppr.find(calkit.docx._tag(calkit.docx.W, "spacing"))
                if spacing is None:
                    spacing = ET.Element(
                        calkit.docx._tag(calkit.docx.W, "spacing")
                    )
                    # In schema order, before what follows spacing
                    later = {
                        calkit.docx._tag(calkit.docx.W, t)
                        for t in (
                            "ind",
                            "contextualSpacing",
                            "mirrorIndents",
                            "suppressOverlap",
                            "jc",
                            "textDirection",
                            "textAlignment",
                            "textboxTightWrap",
                            "outlineLvl",
                            "divId",
                            "cnfStyle",
                            "rPr",
                            "sectPr",
                            "pPrChange",
                        )
                    }
                    ppr.insert(
                        next(
                            (k for k, c in enumerate(ppr) if c.tag in later),
                            len(ppr),
                        ),
                        spacing,
                    )
                before_attr = calkit.docx._tag(calkit.docx.W, "before")
                if int(spacing.get(before_attr, "0") or 0) < 240:
                    spacing.set(before_attr, "240")
            rebuilt.add(id(blk))
            for q in table.iter(w_p):
                block_of[q] = blk
        return block_of, rebuilt

    # The stage that builds the PDF, which for a latex stage is implied by
    # its target rather than listed as an output
    project_dir, ck_info, found = calkit.pipeline.find_document_stages(
        pdf_path, kinds=["latex"]
    )
    stage_name: str | None = None
    if project_dir is not None and found:
        stage_name, latex_stage = found[0]
        if source is None and isinstance(latex_stage, LatexStage):
            source = os.path.relpath(
                os.path.join(
                    project_dir,
                    latex_stage.wdir or "",
                    latex_stage.target_path,
                )
            )
    else:
        project_dir = None
        ck_info = calkit.load_calkit_info()
        stage_name = calkit.pipeline.get_stage_for_output(pdf_path, ck_info)
    stages = ck_info.get("pipeline", {}).get("stages", {})
    if source is None and stage_name is not None:
        source = stages[stage_name].get("target_path")
    if source is None:
        source = Path(pdf_path).with_suffix(".tex").as_posix()
    source = Path(source).as_posix()
    if not os.path.isfile(source):
        raise_error(f"Source {source} does not exist; pass --source")
    if stage_name is not None:
        typer.echo(f"Running stage {stage_name} to make sure the PDF is fresh")
        subprocess.run(
            [sys.executable, "-m", "calkit", "run", stage_name],
            check=True,
            cwd=project_dir,
        )
    if not os.path.isfile(pdf_path):
        raise_error(f"{pdf_path} does not exist")
    if output is None:
        output = (
            Path(pdf_path)
            .with_name(Path(pdf_path).stem + "-for-review.docx")
            .as_posix()
        )
    if os.path.exists(output) and not force:
        raise_error(f"{output} already exists; use --force to overwrite it")
    if engine is None:
        engine = (
            "word" if calkit.office.app_installed("word") else "libreoffice"
        )
    # Converted beside the output, then read in and removed, so a failed
    # export doesn't leave the bare conversion where the export goes
    bare = Path(output).with_suffix(".bare.docx").as_posix()
    if engine == "word":
        typer.echo("Converting the PDF with Word")
        try:
            calkit.docx.pdf_to_docx(pdf_path, bare)
        except RuntimeError as e:
            raise_error(
                f"{e}\nTo convert from the source instead, use "
                "--engine libreoffice"
            )
    elif engine == "libreoffice":
        import shlex

        soffice = calkit.docx.find_soffice()
        if soffice is None:
            raise_error(
                "Converting without Word requires LibreOffice; install it "
                "with 'calkit install libreoffice'"
            )
        if not calkit.docx.libreoffice_has_math(soffice):
            raise_error(
                "LibreOffice's Math component is missing, so equations would "
                "come out empty; install it with 'calkit install libreoffice'"
            )
        typer.echo("Converting the source with TeX4ht and LibreOffice")
        # TeX4ht runs beside the source, since its ODT misses equations
        # when built elsewhere, under a job name of its own so it leaves
        # the PDF build's files alone. What it adds there is cleared up.
        # The result goes in the project, where a containerized TeX can
        # write it.
        src_dir = os.path.dirname(source) or "."
        job = Path(source).stem + "-calkit-docx"
        build = os.path.join(calkit.latex.DOCX_BUILD_DIR, Path(source).stem)
        shutil.rmtree(build, ignore_errors=True)
        # Under .calkit/local, which keeps itself out of Git
        calkit.ensure_local_dir()
        os.makedirs(build)
        # The PDF build's bibliography, since TeX4ht doesn't run BibTeX
        bbl = Path(source).with_suffix(".bbl")
        if bbl.is_file():
            shutil.copy(bbl, os.path.join(src_dir, job + ".bbl"))
        m4h = [
            "make4ht",
            "--format",
            "odt",
            "--jobname",
            job,
            "--output-dir",
            os.path.relpath(build, src_dir),
            os.path.basename(source),
            "mathml",
        ]
        environment = (
            stages[stage_name].get("environment") if stage_name else None
        )

        def listing() -> set[str]:
            # Files under the source's directory, not under hidden ones
            out: set[str] = set()
            for d, dirs, files in os.walk(src_dir):
                dirs[:] = [x for x in dirs if not x.startswith(".")]
                out.update(
                    os.path.relpath(os.path.join(d, f), src_dir) for f in files
                )
            return out

        existing = listing() - {job + ".bbl"}
        # Dated like the PDF, so \today matches it and a rebuild of an
        # unchanged source doesn't change
        tex_env_vars = _tex_env_vars(
            calkit.latex.get_source_date_epoch(source)
        )
        # A TeX Live environment gets TeX4ht beside its lock rather than in
        # it, since a conversion isn't part of the pipeline, and runs it as
        # a system TeX would, since the shell the other environments run it
        # with isn't on Windows
        texlive_env = _get_texlive_env(environment, dep="make4ht")
        m4h_env = os.environ | tex_env_vars
        if texlive_env is not None:
            from calkit.environments import texlive as env_texlive

            try:
                view_dir = env_texlive.check_with_extra_packages(
                    *texlive_env, env_texlive.TEX4HT_PACKAGES
                )
            except (ValueError, RuntimeError, OSError) as e:
                raise_error(f"Environment '{texlive_env[0]}': {e}")
            m4h_env = env_texlive.get_run_env_vars(view_dir) | tex_env_vars
            m4h = env_texlive.get_run_cmd(m4h, m4h_env)
        # TeX can loop forever, e.g., older TeX4ht on a cases environment,
        # so a run gets a time limit, and loses its LaTeX child with it
        import time

        limit = 600
        timed_out = False
        try:
            if texlive_env is not None or (
                environment is None and calkit.check_dep_exists("make4ht")
            ):
                import signal

                proc = subprocess.Popen(
                    m4h,
                    cwd=src_dir,
                    env=m4h_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    start_new_session=sys.platform != "win32",
                )
                try:
                    out, _ = proc.communicate(timeout=limit)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    if sys.platform == "win32":
                        subprocess.run(
                            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                            capture_output=True,
                        )
                    else:
                        os.killpg(proc.pid, signal.SIGKILL)
                    out, _ = proc.communicate()
            else:
                # Inside the environment, e.g., a container, which stops
                # with everything in it when the shell exits
                run = shlex.join(m4h)
                cd = (
                    f"cd {shlex.quote(src_dir)} && if command -v timeout "
                    f">/dev/null; then timeout {limit} {run}; else {run}; fi"
                )
                started = time.monotonic()
                res = subprocess.run(
                    _tex_cmd(
                        ["sh", "-c", cd],
                        environment=environment,
                        no_check=True,
                        verbose=False,
                        dep="make4ht",
                        env_vars=tex_env_vars,
                    ),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                )
                # By the time, since the environment may not pass on the
                # timeout's exit code
                out = res.stdout
                timed_out = bool(res.returncode) and (
                    time.monotonic() - started >= limit
                )
            Path(build, "make4ht.log").write_bytes(out)
        finally:
            # TeX's log is kept with the build, for when something's wrong
            tex_log = os.path.join(src_dir, job + ".log")
            if os.path.isfile(tex_log):
                shutil.move(tex_log, build)
            # It also writes figures converted to images beside them, named
            # after them
            for leftover in listing() - existing:
                name = os.path.basename(leftover)
                if name.startswith(job) or re.search(
                    r"-\.(png|svg|jpe?g)(\.4og)?$", name
                ):
                    os.remove(os.path.join(src_dir, leftover))
        odt = os.path.join(build, job + ".odt")
        has_text = False
        if os.path.isfile(odt):
            import zipfile

            with zipfile.ZipFile(odt) as z:
                content = z.read("content.xml")
                has_text = b"<text:p" in content or b"<text:h" in content
        if timed_out:
            raise_error(
                f"TeX4ht didn't finish converting the source in {limit} "
                f"seconds; see the logs in {build}. An older TeX Live's "
                "TeX4ht can loop on some math, e.g., cases."
            )
        if not has_text:
            raise_error(
                "TeX4ht could not convert the source; see the logs in "
                f"{build}. Its make4ht comes with TeX Live's tex4ht package."
            )
        try:
            calkit.docx.odt_to_docx(odt, bare)
        except RuntimeError as e:
            raise_error(f"{e}\nTeX4ht's logs are in {build}")
    elif engine == "pandoc":
        import tempfile

        if calkit.docx.find_pandoc() is None:
            raise_error(
                "Converting with Pandoc requires Pandoc; run "
                "'calkit install pandoc'"
            )
        typer.echo("Converting the source with Pandoc")
        # What TeX worked out, e.g., numbers and citations, comes from the
        # build beside the PDF or the source
        found_aux: dict[str, str] = {}
        for ext in (".aux", ".bbl"):
            for base in (Path(pdf_path), Path(source)):
                picture = base.with_suffix(ext)
                if picture.is_file():
                    found_aux[ext] = picture.read_text(
                        encoding="utf-8", errors="replace"
                    )
                    break
        if ".aux" not in found_aux:
            warn(
                "No .aux beside the PDF or source, so references and "
                "citations show as ??; build the document first"
            )
        tex_dir = Path(source).parent
        drawn = tempfile.mkdtemp()

        def find_image(path: str) -> str | None:
            # A picture in the source as one Word can show, drawing a PDF
            for picture in [tex_dir / path] + [
                tex_dir / (path + ext)
                for ext in (".pdf", ".png", ".jpg", ".jpeg")
            ]:
                if not picture.is_file():
                    continue
                if picture.suffix.lower() != ".pdf":
                    return picture.resolve().as_posix()
                png = os.path.join(
                    drawn, f"{len(os.listdir(drawn))}-{picture.stem}.png"
                )
                if calkit.docx.pdf_to_png(str(picture), png):
                    return png
                warn(f"Couldn't draw {picture} for Word")
                return None
            return None

        try:
            text = calkit.latex.prepare_for_pandoc(
                calkit.latex.flatten(source),
                found_aux.get(".aux", ""),
                found_aux.get(".bbl", ""),
                find_image,
            )
            reference = os.path.join(drawn, "reference.docx")
            Path(reference).write_bytes(calkit.docx.make_reference_doc())
            pandoc_docx = calkit.docx._pandoc(
                [
                    "-f",
                    "latex",
                    "-t",
                    "docx",
                    "-o",
                    "-",
                    "--resource-path",
                    tex_dir.as_posix() or ".",
                    "--reference-doc",
                    reference,
                ],
                text.encode(),
            )
        except RuntimeError as e:
            raise_error(str(e))
        finally:
            shutil.rmtree(drawn, ignore_errors=True)
        Path(bare).write_bytes(pandoc_docx)
    else:
        raise_error("--engine must be 'word', 'libreoffice', or 'pandoc'")
    try:
        doc = calkit.docx.Document(bare)
    finally:
        os.remove(bare)
    doc.path = output
    lines = calkit.latex.flatten(source)
    blks = calkit.latex.blocks(lines)
    # The document's macro definitions, for converting math and tables
    preamble = "\n".join(
        ln.text
        for ln in lines
        if re.match(
            r"\s*\\(newcommand|renewcommand|providecommand|"
            r"DeclareMathOperator|def)\b",
            ln.text,
        )
    )
    paras = doc.paragraphs
    matched = calkit.latex.align([p.text for p in paras], blks)
    # Tables come from the source too, converted by Pandoc, since Word's
    # import can merge their rows, drop a header, or leave math as text.
    # Each replaces the Word table holding most of its cells, with what
    # Word put beside it from the table, e.g., a header row, and nothing
    # anchored elsewhere.
    rebuilt: set[int] = set()
    table_blks = [
        b
        for b in blks
        if b.display is None
        and re.search(
            r"\\begin\s*\{("
            + "|".join(re.escape(e) for e in calkit.docx.TABLE_ENVS)
            + r")\}",
            "\n".join(ln.text for ln in b.lines),
        )
    ]
    if (
        engine in ("word", "pandoc")
        and table_blks
        and calkit.docx.find_pandoc() is not None
    ):
        block_of, rebuilt = rebuild_tables(
            doc, paras, matched, table_blks, preamble
        )
        if rebuilt:
            doc._parents = {c: p for p in doc.doc.iter() for c in p}
            paras = doc.paragraphs
            matched = [block_of.get(p.element) for p in paras]
    # Pieces of a paragraph Word's import split, e.g., at a page break,
    # join again, with anything floated between them after
    if engine == "word":
        from collections import Counter
        from xml.etree import ElementTree as ET

        body = doc.doc.find(calkit.docx._tag(calkit.docx.W, "body"))
        assert body is not None
        w_ppr = calkit.docx._tag(calkit.docx.W, "pPr")
        w_sect = f"{w_ppr}/{calkit.docx._tag(calkit.docx.W, 'sectPr')}"
        block_of = {p.element: b for p, b in zip(paras, matched)}
        floats = {
            p.element for p, b in zip(paras, matched) if b and b.floating
        }
        w_jc_path = f"{w_ppr}/{calkit.docx._tag(calkit.docx.W, 'jc')}"
        w_val = calkit.docx._tag(calkit.docx.W, "val")
        after_jc = {
            calkit.docx._tag(calkit.docx.W, t)
            for t in (
                "textDirection",
                "textAlignment",
                "textboxTightWrap",
                "outlineLvl",
                "divId",
                "cnfStyle",
                "rPr",
                "sectPr",
                "pPrChange",
            )
        }

        def get_jc(el: Any) -> str | None:
            jc = el.find(w_jc_path)
            return None if jc is None else jc.get(w_val)

        # How the body text is aligned: as most long paragraphs are
        counts = Counter(
            get_jc(p.element)
            for p in paras
            if p.element is not None and len(p.text) > 200
        )
        usual_jc = counts.most_common(1)[0][0] if counts else None

        def is_usual(jc: str | None) -> bool:
            return bool(counts) and jc == usual_jc

        for i in range(len(paras) - 1, 0, -1):
            part1, part2, blk = paras[i - 1], paras[i], matched[i]
            # Not table rows, broken lines, the title and authors, or a
            # heading like "Abstract"
            if (
                blk is None
                or matched[i - 1] is not blk
                or blk.preamble
                or (
                    re.match(r"\s*\\begin\{", blk.lines[0].text) is not None
                    and len(part1.text.split()) <= 2
                )
                or (
                    blk.floating
                    and not re.match(r"\s*\\caption\b", blk.lines[0].text)
                )
                or any(
                    "\\\\" in calkit.latex._strip_comments(ln.text)
                    for ln in blk.lines
                )
                or part1.element is None
                or part2.element is None
                or doc._parents.get(part1.element) is not body
                or doc._parents.get(part2.element) is not body
                or part1.element.find(w_sect) is not None
                or part2.element.find(w_sect) is not None
            ):
                continue
            children = list(body)
            between = children[
                children.index(part1.element) + 1 : children.index(
                    part2.element
                )
            ]
            if not all(
                all(
                    q in floats or not doc.linear_text(q).strip()
                    for q in u.iter(calkit.docx._tag(calkit.docx.W, "p"))
                )
                for u in between
            ):
                continue
            # No space inside a word broken across the pieces, which a
            # hyphen goes back into below if the word has one
            word_end = re.search(r"(\w+)$", part1.text)
            word_start = re.match(r"(\w+)", part2.text)
            sep = " "
            if part1.text.endswith("-") or (
                word_end is not None
                and word_start is not None
                and re.search(
                    rf"(?<!\w){word_end[1]}-?{word_start[1]}(?!\w)",
                    blk.text,
                    re.I,
                )
                and not re.search(
                    rf"(?<!\w){word_end[1]}\s+{word_start[1]}(?!\w)",
                    blk.text,
                    re.I,
                )
            ):
                sep = ""
            if doc.linear_text(part1.element)[-1:].isspace():
                sep = ""
            if sep:
                sep_run = ET.SubElement(
                    part1.element, calkit.docx._tag(calkit.docx.W, "r")
                )
                sep_t = ET.SubElement(
                    sep_run, calkit.docx._tag(calkit.docx.W, "t")
                )
                sep_t.text = sep
                sep_t.set(calkit.docx.XML_SPACE, "preserve")
            # Aligned as body text usually is, else as the longer piece,
            # since Word's import can align a one-line piece right
            jc1 = part1.element.find(w_jc_path)
            jc2 = part2.element.find(w_jc_path)
            v1, v2 = get_jc(part1.element), get_jc(part2.element)
            longer = len(doc.linear_text(part2.element)) > len(
                doc.linear_text(part1.element)
            )
            if v1 != v2 and (is_usual(v2) or (longer and not is_usual(v1))):
                ppr1 = part1.element.find(w_ppr)
                if ppr1 is None:
                    ppr1 = ET.Element(w_ppr)
                    part1.element.insert(0, ppr1)
                if jc1 is not None:
                    at = list(ppr1).index(jc1)
                    ppr1.remove(jc1)
                else:
                    # In schema order, before what follows alignment
                    at = next(
                        (k for k, c in enumerate(ppr1) if c.tag in after_jc),
                        len(ppr1),
                    )
                if jc2 is not None:
                    ppr1.insert(at, deepcopy(jc2))
            for child in list(part2.element):
                if child.tag != w_ppr:
                    part2.element.remove(child)
                    part1.element.append(child)
            body.remove(part2.element)
            doc._parents = {c: p for p in doc.doc.iter() for c in p}
        paras = doc.paragraphs
        matched = [block_of.get(p.element) for p in paras]
    # Word's PDF import drops a hyphen ending a line even when the word has
    # it, e.g., "two-dimensional" as "twodimensional", so it goes back where
    # the paragraph's source spells the word with it and never without
    if engine == "word":
        for para, blk in zip(paras, matched):
            if blk is None or para.element is None:
                continue
            words = re.findall(
                r"(?<![\w-])\w*[^\W\d_]\w*(?:-\w+)+(?![\w-])", blk.text
            )
            for word in dict.fromkeys(words):
                pattern = re.compile(
                    r"(?<![\w-])"
                    + "(-?)".join(re.escape(w) for w in word.split("-"))
                    + r"(?![\w-])",
                    re.IGNORECASE,
                )
                if any("" in m.groups() for m in pattern.finditer(blk.text)):
                    continue
                text = doc.linear_text(para.element)
                # From the end, so earlier offsets still hold
                for m in reversed(list(pattern.finditer(text))):
                    for k in reversed(range(1, len(m.groups()) + 1)):
                        if not m.group(k):
                            doc.insert_text(para.element, m.start(k), "-")
            # Likewise the space between a number and a word after it, e.g.,
            # a unit, "20 K" as "20K", where the source never
            # joins them
            pairs = re.findall(
                r"(?<![\w.])(\d+(?:[.,]\d+)*) ([^\W\d_]\w*)", blk.text
            )
            for num, word in dict.fromkeys(pairs):
                joined = (
                    rf"(?<![\w.]){re.escape(num)}(?={re.escape(word)}(?!\w))"
                )
                if re.search(joined, blk.text):
                    continue
                text = doc.linear_text(para.element)
                for m in reversed(list(re.finditer(joined, text))):
                    doc.insert_text(para.element, m.end(), " ")
        paras = doc.paragraphs
    # Bookmark each anchored paragraph; a block rendering as several
    # paragraphs gets numbered suffixes
    original: dict[str, str] = {}
    para_for_block: dict[int, Any] = {}
    seen: dict[str, int] = {}
    for i, (para, blk) in enumerate(zip(paras, matched)):
        if blk is None or para.element is None:
            continue
        name = calkit.latex.make_bookmark_name(blk.path, blk.lineno)
        seen[name] = seen.get(name, 0) + 1
        if seen[name] > 1:
            name = f"{name}_{seen[name]}"
        doc.add_bookmark(para.element, name, 9000 + i)
        original[name] = para.text
        para_for_block.setdefault(id(blk), para.element)
    # Display math goes in as Word equations converted from the source,
    # replacing what Word's PDF import or TeX4ht made of it
    equations: dict[str, str] = {}
    # Inline math placed from the source, by element, with which of its
    # block's inline math it is
    placed_math: dict[int, tuple[Any, int]] = {}
    left_as_imported = 0
    has_display = any(b.display for b in blks)
    # Word's PDF import leaves inline math as text and pictures, which
    # TeX4ht doesn't, so only then does it need converting too
    has_inline = engine == "word" and any(b.inline_math for b in blks)
    inline_count = 0
    if (has_display or has_inline) and calkit.docx.find_pandoc() is None:
        import calkit.install

        typer.echo("Pandoc converts equations from the source to Word's")
        calkit.install.prompt_and_install(
            "pandoc", interactive=sys.stdin.isatty()
        )
    if (has_display or has_inline) and calkit.docx.find_pandoc() is None:
        warn(
            "Pandoc isn't installed, so equations are as converted "
            "with the document; run 'calkit install pandoc' to fix that"
        )
    elif has_display or has_inline:
        from xml.etree import ElementTree as ET

        version = calkit.docx.get_pandoc_version()
        aligned = any(
            b.display
            and (
                b.display.rstrip("*") in calkit.latex._MULTIROW_ENVS
                or re.search(
                    r"\\begin\{(aligned|gathered|split)",
                    "\n".join(ln.text for ln in b.lines),
                )
            )
            for b in blks
        )
        if aligned and version is not None and version < (3, 8):
            warn(
                f"Pandoc {'.'.join(map(str, version))} lays out some "
                "equations, e.g., aligned ones, unlike newer versions; "
                "update it to 3.8 or newer for them to match"
            )
        eq_num = r"\(([A-Z]?\.?\d+(?:\.\d+)*[a-z]?)\)"
        first: dict[int, int] = {}
        last: dict[int, int] = {}
        for i, blk in enumerate(matched):
            if blk is not None:
                first.setdefault(id(blk), i)
                last[id(blk)] = i
        # Displays grouped by the anchored prose paragraphs around them,
        # only where nothing but displays sits between those in the source,
        # so no unanchored prose is taken for equation fragments
        groups: dict[tuple[int, int], list[calkit.latex.Block]] = {}
        for j, blk in enumerate(blks):
            if not blk.display:
                continue
            jb = next(
                (k for k in range(j - 1, -1, -1) if id(blks[k]) in last), None
            )
            # The next prose after, skipping figures and tables, which can
            # float in between
            ja = next(
                (
                    k
                    for k in range(j + 1, len(blks))
                    if not blks[k].floating
                    and jb is not None
                    and first.get(id(blks[k]), -1) > last[id(blks[jb])]
                ),
                None,
            )
            if (
                jb is None
                or ja is None
                or not all(b.display or b.floating for b in blks[jb + 1 : ja])
            ):
                left_as_imported += 1
                continue
            key = (last[id(blks[jb])], first[id(blks[ja])])
            groups.setdefault(key, []).append(blk)
        # What goes: what the gap holds that's too short or small to be
        # anything but equation fragments, by the body element it's in.
        # Word lays some displays out in tables of its own, which go too
        # if all else they hold is the prose on either side, moved out.
        emu_limit = int(1.5 * 914400)
        # A figure without a caption, in a float or not, could be any tall
        # picture, so then none go
        captionless, depth, captioned = False, 0, False
        for ln in lines:
            code = calkit.latex._strip_comments(ln.text)
            for m in re.finditer(
                r"\\(begin|end)\{(figure|wrapfigure|sidewaysfigure)\*?\}"
                r"|\\(caption|includegraphics)\b",
                code,
            ):
                if m.group(1) == "begin":
                    depth, captioned = depth + 1, captioned and depth > 0
                elif m.group(1) == "end":
                    depth = max(0, depth - 1)
                    if depth == 0 and not captioned:
                        captionless = True
                elif m.group(3) == "caption":
                    captioned = True
                elif depth == 0:
                    captionless = True
        w_body = doc.doc.find(calkit.docx._tag(calkit.docx.W, "body"))
        assert w_body is not None
        w_p = calkit.docx._tag(calkit.docx.W, "p")
        w_tbl = calkit.docx._tag(calkit.docx.W, "tbl")

        def text_of(el: Any) -> str:
            return "".join(
                t.text or ""
                for t in el.iter(calkit.docx._tag(calkit.docx.W, "t"))
            )

        anchored = {p.element for p, b in zip(paras, matched) if b is not None}
        captions = {
            p.element
            for p, b in zip(paras, matched)
            if b is not None and b.floating
        }

        def fragment(el: Any, context: str) -> bool:
            # Never prose: anything anchored to the source, e.g., a caption
            # that floated in, or reading like the prose around it, e.g.,
            # the rest of a paragraph broken across a column. Equation
            # fragments have few words, e.g., "Q(σprodβprod)νprod".
            text = text_of(el)
            words = set(re.findall(r"[a-zA-Z]{3,}", text.lower()))
            # A single shared word is often a symbol, e.g., "RPFR =, (2)"
            # after prose defining RPFR, and a number ends a display
            prose_like = (
                len(words) >= 2
                and calkit.latex.similarity(text, context) >= 0.5
                and not calkit.latex.equation_fragment(text)
            )
            if el in anchored or len(words) > 3 or prose_like:
                return False
            tall = any(
                int(e.get("cy", "0")) > emu_limit
                for e in el.iter(
                    "{http://schemas.openxmlformats.org/drawingml/2006/"
                    "wordprocessingDrawing}extent"
                )
            )
            if not tall:
                return True
            if captionless:
                return False
            # A tall picture is a figure where there's a caption beside it,
            # past any other pictures, else a display drawn as one
            children = list(w_body)
            i = children.index(unit_of(el))
            for step in (-1, 1):
                k = i + step
                while (
                    0 <= k < len(children) and not text_of(children[k]).strip()
                ):
                    k += step
                if not 0 <= k < len(children):
                    continue
                near = children[k]
                if any(q in captions for q in near.iter(w_p)) or re.match(
                    r"\s*(Figure|Fig\.|Table|Scheme|Chart)\s+[A-Z]?\.?\d",
                    text_of(near),
                ):
                    return False
            return True

        def unit_of(el: Any) -> Any:
            while doc._parents.get(el) is not w_body:
                el = doc._parents[el]
            return el

        # Paragraphs in text boxes aren't listed, e.g., a drawn fraction bar
        listed = {p.element for p in paras}
        claimed: set[Any] = set()
        plans = []
        for (before, after), group in groups.items():
            ends = {paras[before].element, paras[after].element}
            context = " ".join(
                b.text for b in (matched[before], matched[after]) if b
            )
            # Everything in the body from the one anchor to the other,
            # since a paragraph of only math or a picture isn't listed
            children = list(w_body)
            lo = children.index(unit_of(paras[before].element))
            hi = children.index(unit_of(paras[after].element))
            gap: list[Any] = []
            for unit in children[lo : hi + 1]:
                if (
                    unit in ends
                    or unit in claimed
                    or unit.tag
                    not in (
                        w_p,
                        w_tbl,
                    )
                ):
                    continue
                held = [
                    q
                    for q in unit.iter(w_p)
                    if q not in ends and (q in listed or unit.tag == w_p)
                ]
                if held and all(fragment(q, context) for q in held):
                    gap.append(unit)
            claimed.update(gap)
            if not gap:
                left_as_imported += len(group)
                continue
            numbers = re.findall(
                eq_num,
                " ".join(
                    text_of(q)
                    for u in gap
                    for q in u.iter(w_p)
                    if q not in ends
                ),
            )
            # Word sometimes runs the last number into the next paragraph
            lead = re.match(r"\s*" + eq_num + r"\s*", paras[after].text)
            if lead is not None:
                numbers.append(lead.group(1))
            plans.append(
                (group, gap, numbers, lead, paras[before], paras[after])
            )
        pieces = [
            (blk, k, tex, numbered)
            for group, *_ in plans
            for blk in group
            for k, (tex, numbered) in enumerate(blk.rows)
        ]
        maths = calkit.docx.latex_to_omml([p[2] for p in pieces], preamble)
        converted = dict(zip([(id(p[0]), p[1]) for p in pieces], maths))
        # What each link within the document shows, e.g., an equation's
        # number, by the bookmark it goes to
        link_text = {
            h.get(calkit.docx._tag(calkit.docx.W, "anchor"), ""): "".join(
                t.text or ""
                for t in h.iter(calkit.docx._tag(calkit.docx.W, "t"))
            ).strip()
            for h in doc.doc.iter(calkit.docx._tag(calkit.docx.W, "hyperlink"))
        }
        bid = 100000
        last_number: str | None = None
        for group, gap, numbers, lead, before_para, after_para in plans:
            if any(
                converted.get((id(blk), k)) is None
                for blk in group
                for k in range(len(blk.rows))
            ):
                left_as_imported += len(group)
                continue
            rows: list[tuple[Any, str | None, str]] = []
            for blk in group:
                name = calkit.latex.make_bookmark_name(blk.path, blk.lineno)
                for k, (tex, numbered) in enumerate(blk.rows):
                    number = numbers.pop(0) if numbered and numbers else None
                    # TeX4ht doesn't write every number out as text, so a
                    # missing one follows on from the one before
                    prev = re.fullmatch(r"(.*?)(\d+)", last_number or "")
                    if numbered and number is None and prev is not None:
                        number = prev.group(1) + str(int(prev.group(2)) + 1)
                    last_number = number or last_number
                    rows.append(
                        (
                            converted[(id(blk), k)],
                            number,
                            name if k == 0 else f"{name}_r{k + 1}",
                        )
                    )
            # Prose inside a table of Word's that's going moves out of it
            for para, unit, end in (
                (before_para, gap[0], False),
                (after_para, gap[-1], True),
            ):
                if para.element is not None and para.element in unit.iter(w_p):
                    doc.move_out(para.element, unit, after=end)
            # The conversion's own bookmarks on the equations, which
            # references in the text link to, wholly inside what's replaced,
            # each on the row whose number the references show
            w_name = calkit.docx._tag(calkit.docx.W, "name")
            w_id = calkit.docx._tag(calkit.docx.W, "id")
            ended = {
                e.get(w_id)
                for el in gap
                for e in el.iter(
                    calkit.docx._tag(calkit.docx.W, "bookmarkEnd")
                )
            }
            row_of = {num: i for i, (_, num, _) in enumerate(rows) if num}
            keep: dict[int, list[tuple[str, str]]] = {}
            for el in gap:
                for b in el.iter(
                    calkit.docx._tag(calkit.docx.W, "bookmarkStart")
                ):
                    name = b.get(w_name, "")
                    if name in original or b.get(w_id) not in ended:
                        continue
                    row = row_of.get(link_text.get(name, ""), 0)
                    keep.setdefault(row, []).append((name, b.get(w_id, "")))
            doc.insert_equations(gap[0], rows, bid, keep=keep)
            bid += len(rows)
            for el in gap:
                doc.remove(el)
            if lead is not None and after_para.element is not None:
                doc.trim_start(after_para.element, lead.end())
            for math, _, name in rows:
                equations[name] = ET.tostring(math, encoding="unicode")
        # Inline math: in each anchored paragraph, what's between the words
        # of prose on either side of it in the source, which may be text,
        # pictures or both, goes in as an equation

        marks = (
            calkit.latex.REF_MARK
            + calkit.latex.CITE_MARK
            + calkit.latex.TEXT_CITE_MARK
        )
        # What a reference renders as, e.g., "2", "A.4", or "Appendix A",
        # and a parenthetical citation, e.g., "(Lee, 2020)" or "[3]"
        ref_re = (
            r"(?:(?:Appendix|Section|Sec\.|Chapter|Figure|Fig\.|Table|"
            r"Equation|Eq\.)\s*)?[\w.]*\w"
        )
        cite = r"\([^()]*\)|\[[^\]]*\]"
        # What each mark renders as; a textual citation with its authors
        # outside, e.g., "Lee and Kim (2020)"
        mark_res = {
            calkit.latex.REF_MARK: ref_re,
            calkit.latex.CITE_MARK: cite,
            calkit.latex.TEXT_CITE_MARK: (
                r"[A-Z][^\s()\[\]]*"
                r"(?:\s+(?:et\s+al\.?|and|&|[A-Z][^\s()\[\]]*))*\s*"
                rf"(?:{cite})"
            ),
        }

        def tokens(prose: str) -> list[str]:
            # Numbers count, e.g., a table cell "0.05" after the math
            return re.findall(r"[A-Za-z0-9]+", prose)

        def make_words_re(
            ws: list[str], head: bool = True, tail: bool = True
        ) -> re.Pattern[str]:
            # Bounded by what the ends aren't, since Word's import can drop
            # a space between a number and a unit, e.g., "20K", where the
            # source doesn't run the math into them
            head_cls = "0-9" if ws[0][0].isdigit() else "A-Za-z"
            tail_cls = "0-9" if ws[-1][-1].isdigit() else "A-Za-z"
            return re.compile(
                (rf"(?<![{head_cls}])" if head else "")
                + r"[^A-Za-z0-9]*".join(map(re.escape, ws))
                + (rf"(?![{tail_cls}])" if tail else "")
            )

        def find_starts(text: str, cursor: int, before: str) -> list[int]:
            # Where the math could start: after each place the words before it
            # are, those the punctuation after them matches first
            near = tokens(re.split(f"[{marks}]", before)[-1])
            near = near or tokens(before)
            out: list[tuple[bool, int]] = []
            for n in (3, 2) if near else (0,):
                bw = near[-n:] if n else []
                tail = before
                spots = [cursor]
                if bw:
                    tail = before[before.rfind(bw[-1]) + len(bw[-1]) :]
                    spots = [
                        m.end()
                        for m in make_words_re(bw, tail=bool(tail)).finditer(
                            text, cursor
                        )
                    ]
                for start in spots:
                    # Past the prose's own punctuation, e.g., "(" before the
                    # math
                    whole = True
                    for ch in tail.replace(" ", ""):
                        while start < len(text) and text[start].isspace():
                            start += 1
                        m = None
                        if ch in marks:
                            m = re.compile(mark_res[ch]).match(text, start)
                        if m is not None:
                            start = m.end()
                        elif text[start : start + 1] == ch:
                            start += 1
                        else:
                            whole = False
                            break
                    while start < len(text) and text[start].isspace():
                        start += 1
                    out.append((not whole, start))
            return [
                s for _, s in sorted(dict.fromkeys(out), key=lambda c: c[0])
            ]

        def find_end(
            text: str, start: int, after: str, tex: str, is_last: bool
        ) -> int | None:
            aw = tokens(re.split(f"[{marks}]", after)[0])[:2]
            aw = aw or tokens(after)[:2]
            head = (after[: after.find(aw[0])] if aw else after).replace(
                " ", ""
            )
            end = len(text)
            if aw:
                m = make_words_re(
                    aw, head=bool(head) or after[:1].isspace()
                ).search(text, start)
                if m is None:
                    return None
                end = m.start()
            elif head and not is_last:
                # Only punctuation before more math, e.g., the dash in
                # $1$--$2$, so where the math reads as its source
                want = calkit.latex.keep_letters_and_digits(
                    calkit.latex.get_math_text(tex)
                )
                for m in re.finditer(re.escape(head[0]), text[start:]):
                    if (
                        calkit.latex.keep_letters_and_digits(
                            text[start : start + m.start()]
                        )
                        == want
                    ):
                        return start + len(
                            text[start : start + m.start()].rstrip()
                        )
                return None
            # Back before the prose's punctuation, e.g., ")" after the math
            for ch in reversed(head):
                while end > start and text[end - 1].isspace():
                    end -= 1
                if ch in marks:
                    m = re.compile(f"(?:{mark_res[ch]})$").search(
                        text, start, end
                    )
                    if m is None:
                        break
                    end = m.start()
                    continue
                if text[end - 1 : end] != ch:
                    break
                end -= 1
            while end > start and text[end - 1].isspace():
                end -= 1
            return end

        def needs_space(spaced: bool, text: str, at: int) -> bool:
            # The source has a space there and the paragraph has prose
            return spaced and 0 <= at < len(text) and not text[at].isspace()

        def mathlike(region: str, tex: str) -> bool:
            # Math as Word renders it has no prose words in it, nor digits
            # its source doesn't, e.g., "x ≠ 1, 2" isn't $x=1$
            words = re.findall(r"[A-Za-z]{4,}", region)
            rendered = calkit.latex.keep_letters_and_digits(
                calkit.latex.get_math_text(tex)
            )
            # Or with big operators as the letters TeX's math extension
            # font has them at, which Word's import can read, e.g., \sum as P
            drawn = calkit.latex.keep_letters_and_digits(
                calkit.latex.get_math_text(
                    re.sub(
                        r"\\(sum|prod|int|oint)(?![A-Za-z])",
                        lambda m: {
                            "sum": " P ",
                            "prod": " Q ",
                            "int": " R ",
                        }.get(str(m.group(1)), " H "),
                        tex,
                    )
                )
            )
            return (
                bool(region.strip())
                and all(
                    calkit.latex.keep_letters_and_digits(w) in rendered
                    or calkit.latex.keep_letters_and_digits(w) in drawn
                    for w in words
                )
                and set(re.findall(r"\d", region))
                <= set(re.findall(r"\d", tex))
            )

        # Each as (paragraph, start, end, LaTeX), and for math Word broke
        # across paragraphs, the rest in the next one as (paragraph, 0,
        # end, None)
        inline: list[tuple[Any, int, int, str | None]] = []
        # Whether each needs a space put back before or after it, which
        # Word's import can drop next to a picture
        pads: list[tuple[bool, bool]] = []
        # The paragraph and offset where the last one placed ended
        pi, cursor = 0, 0

        def place(
            k: int, pre: str, tex: str, shown: str, post: str, is_last: bool
        ) -> bool:
            # The math in paragraph k, or from there into the next; shown is
            # it with the document's macros expanded
            nonlocal pi, cursor
            for s0 in find_starts(texts[k], cursor if k == pi else 0, pre):
                e0 = find_end(texts[k], s0, post, shown, is_last)
                if e0 is not None and mathlike(texts[k][s0:e0], shown):
                    inline.append((els[k], s0, e0, tex))
                    pads.append(
                        (
                            needs_space(pre.endswith(" "), texts[k], s0 - 1),
                            needs_space(post.startswith(" "), texts[k], e0),
                        )
                    )
                    pi, cursor = k, e0
                    return True
                e1 = (
                    find_end(texts[k + 1], 0, post, shown, is_last)
                    if e0 is None and k + 1 < len(els)
                    else None
                )
                if (
                    e1 is not None
                    and mathlike(texts[k][s0:], shown)
                    and mathlike(texts[k + 1][:e1], shown)
                ):
                    inline.append((els[k], s0, len(texts[k]), tex))
                    inline.append((els[k + 1], 0, e1, None))
                    pads.append(
                        (
                            needs_space(pre.endswith(" "), texts[k], s0 - 1),
                            False,
                        )
                    )
                    pads.append(
                        (
                            False,
                            needs_space(
                                post.startswith(" "), texts[k + 1], e1
                            ),
                        )
                    )
                    pi, cursor = k + 1, e1
                    return True
            return False

        if has_inline:
            by_block: dict[int, list[Any]] = {}
            for p, b in zip(paras, matched):
                if b is not None and p.element is not None:
                    by_block.setdefault(id(b), []).append(p.element)
            math_index: dict[int, int] = {}
            for b in blks:
                els = by_block.get(id(b), [])
                texts = [doc.linear_text(el) for el in els]
                pi, cursor = 0, 0
                found = b.inline_math if els and id(b) not in rebuilt else []
                for n, (pre, tex, post) in enumerate(found):
                    # Only a superscript or subscript, e.g., $^{13}$C, stays
                    # as Word's formatted text, easier to edit
                    if re.fullmatch(
                        r"\s*(\{\})?\s*[\^_]\s*(\{[^{}]*\}|\w)\s*", tex
                    ):
                        continue
                    is_last = n == len(found) - 1
                    shown = calkit.latex.expand_macros(
                        tex, b.macros, math=True
                    )
                    # In the paragraph where the last one was, or a later
                    # one when the block continues past a page or float
                    start_len = len(inline)
                    for k in range(pi, len(els)):
                        if place(k, pre, tex, shown, post, is_last):
                            # Which of the block's inline math it is
                            for j in range(start_len, len(inline)):
                                if inline[j][3] is not None:
                                    math_index[j] = n
                            break
            inline_maths = iter(
                calkit.docx.latex_to_omml(
                    [f"${t}$" for *_, t in inline if t is not None], preamble
                )
            )
            inline_omml = [
                next(inline_maths) if t is not None else None
                for *_, t in inline
            ]
            # From the end of each paragraph, so earlier offsets still hold
            order = sorted(
                range(len(inline)),
                key=lambda i: (id(inline[i][0]), -inline[i][1]),
            )
            for i in order:
                el, s0, e0, itex = inline[i]
                math = inline_omml[i]
                if itex is not None and math is None:
                    continue
                pad_lead, pad_trail = pads[i]
                trailed = pad_trail and doc.insert_text(el, e0, " ")
                if pad_lead and doc.insert_text(el, s0, " "):
                    s0, e0 = s0 + 1, e0 + 1
                if doc.replace_range(el, s0, e0, math) and itex is not None:
                    inline_count += 1
                    if math is not None and i in math_index:
                        placed_math[id(math)] = (math, math_index[i])
                    # After a picture there was no text to put it in, so
                    # it starts the text after
                    if pad_trail and not trailed and math is not None:
                        following = list(el)[list(el).index(math) + 1 :]
                        next_t = next(
                            (
                                x
                                for r in following
                                if r.tag
                                == calkit.docx._tag(calkit.docx.W, "r")
                                for x in r.iter(
                                    calkit.docx._tag(calkit.docx.W, "t")
                                )
                            ),
                            None,
                        )
                        if next_t is not None and next_t.text:
                            next_t.text = " " + next_t.text.lstrip()
                            next_t.set(
                                calkit.docx.XML_SPACE,
                                "preserve",
                            )
            # A paragraph Word broke inside the math is whole again, under
            # the first one's bookmark
            for i in range(1, len(inline)):
                first_el, second_el = inline[i - 1][0], inline[i][0]
                if (
                    inline[i][3] is not None
                    or second_el.find(
                        f"{calkit.docx._tag(calkit.docx.W, 'pPr')}/"
                        f"{calkit.docx._tag(calkit.docx.W, 'sectPr')}"
                    )
                    is not None
                ):
                    continue
                skip = {
                    calkit.docx._tag(calkit.docx.W, t)
                    for t in ("pPr", "bookmarkStart", "bookmarkEnd")
                }
                for child in list(second_el):
                    if child.tag not in skip:
                        second_el.remove(child)
                        first_el.append(child)
                doc.remove(second_el)
        doc.prune_media()
        # Keep the equations as the converter reads them back, so a merge
        # can tell what a reviewer changed
        names = list(equations)
        read_back = calkit.docx.omml_to_latex(
            [ET.fromstring(equations[n]) for n in names]
        )
        equations = {n: t for n, t in zip(names, read_back) if t is not None}
        # Trimming a stray number changed a paragraph's text
        original = {
            p.bookmark: p.text
            for p in doc.paragraphs
            if p.bookmark and p.bookmark in original
        }
    if engine == "word":
        restore_formulas(doc, blks)
        doc.prune_media()
        original = {
            p.bookmark: p.text
            for p in doc.paragraphs
            if p.bookmark and p.bookmark in original
        }
    # The inline math placed, as the converter reads it back, by paragraph,
    # so a merge can tell what a reviewer changed in it
    inline_eqs: dict[str, list[tuple[int, str]]] = {}
    held_math: list[tuple[str | None, tuple[Any, int]]] = [
        (p.bookmark, placed_math[id(child)])
        for p in doc.paragraphs
        if p.bookmark and p.element is not None
        for child in p.element
        if id(child) in placed_math
    ]
    # Converted with the document, a paragraph's inline math is its
    # source's in order, where there are as many
    if engine != "word":
        by_mark = {
            calkit.latex.make_bookmark_name(b.path, b.lineno): b
            for b in blks
            if not b.display
        }
        m_omath = calkit.docx._tag(calkit.docx.M, "oMath")
        for p in doc.paragraphs:
            mblk = by_mark.get(p.bookmark or "")
            if mblk is None or p.element is None:
                continue
            found_math = [c for c in p.element if c.tag == m_omath]
            if found_math and len(found_math) == len(mblk.inline_math):
                held_math += [
                    (p.bookmark, (el, k)) for k, el in enumerate(found_math)
                ]
    # Read back with Pandoc, as the display equations are, so without it
    # they're only exported
    if held_math and calkit.docx.find_pandoc() is not None:
        read_back_inline = calkit.docx.omml_to_latex(
            [el for _, (el, _) in held_math]
        )
        for (mark, (_, index)), mtex in zip(held_math, read_back_inline):
            if mtex is not None and mark is not None:
                inline_eqs.setdefault(mark, []).append((index, mtex))
    doc.even_margins()
    # Existing comment blocks in the source go out as Word comments
    threads, anchors, highlights, resolved = [], [], [], []
    for path in sorted({ln.path for ln in lines}):
        file_lines = Path(path).read_text(encoding="utf-8").split("\n")
        for tc in calkit.latex.parse_comments(file_lines, path):
            after = tc.lineno + tc.nlines
            blk = next(
                (b for b in blks if b.path == path and b.lineno >= after), None
            )
            if blk is not None and id(blk) in para_for_block:
                threads.append(tc.messages())
                anchors.append(para_for_block[id(blk)])
                highlights.append(
                    (tc.highlight, tc.highlight_occ) if tc.highlight else None
                )
                resolved.append(tc.resolved)
    doc.add_comments(threads, anchors, highlights, resolved)
    if comment_only:
        doc.protect("comments")
    else:
        doc.track_changes()
    doc.show_all_markup()
    rev, dirty = None, False
    try:
        repo = calkit.git.get_repo()
        rev = repo.head.commit.hexsha
        dirty = any(repo.is_dirty(path=p) for p in {ln.path for ln in lines})
    except Exception:
        pass
    # At random, so each export can be told apart, unless the build is asked
    # to be reproducible, in which case it comes from what was exported
    if os.environ.get("SOURCE_DATE_EPOCH"):
        doc.strip_app_version()
        doc.save()
        export_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                json.dumps(
                    [calkit.get_md5(output), rev, source, original, equations]
                ),
            )
        )
    else:
        export_id = str(uuid.uuid4())
    doc.write_original(
        calkit.docx.Original(
            export_id,
            rev,
            source,
            original,
            doc.media_hashes,
            equations=equations,
            inline=inline_eqs,
        )
    )
    doc.set_identifier(f"calkit-latex-export:{export_id}:{rev or ''}:{source}")
    doc.save()
    record = LatexDocxExport(
        id=export_id,
        created=datetime.datetime.now(datetime.timezone.utc),
        source=source,
        pdf=Path(pdf_path).as_posix(),
        docx=Path(output).as_posix(),
        rev=rev,
        dirty=dirty,
        engine=engine,
        permission="comment" if comment_only else "suggest",
        paragraphs=len(original),
        unanchored=sum(
            1 for p, m in zip(paras, matched) if m is None and p.text
        ),
        comments_exported=len(threads),
        equations=len(equations),
        inline_equations=inline_count,
        files={
            p: "md5:" + calkit.get_md5(p)
            for p in sorted(
                {ln.path for ln in lines}
                | {Path(pdf_path).as_posix(), Path(output).as_posix()}
            )
        },
    )
    # Named by time first, like run logs, so the records list in order
    stamp = (
        record.created.replace(tzinfo=None)
        .isoformat(timespec="seconds")
        .replace(":", "-")
    )
    calkit.ensure_local_dir()
    dirs = [calkit.latex.LOCAL_DOCX_EXPORTS_DIR]
    if log:
        dirs.append(calkit.latex.DOCX_EXPORTS_DIR)
    name = f"{stamp}-{export_id}"
    # Within the same second, e.g., merging the same file twice, a count
    # after the seconds keeps them in order
    n = 1
    while any(os.path.exists(os.path.join(d, name + ".json")) for d in dirs):
        n += 1
        name = f"{stamp}.{n}-{export_id}"
    for d in dirs:
        os.makedirs(d, exist_ok=True)
        with open(
            os.path.join(d, name + ".json"),
            "w",
            encoding="utf-8",
            newline="\n",
        ) as f:
            f.write(record.model_dump_json(indent=2))
    typer.echo(
        f"Wrote {output} ({record.paragraphs} paragraphs anchored, "
        f"{record.unanchored} not, {len(threads)} comments, "
        f"{len(equations)} equations, {inline_count} inline)"
    )
    if left_as_imported:
        warn(
            f"{left_as_imported} displayed equations couldn't be placed and "
            "are as converted with the document"
        )


@latex_app.command(name="merge-docx")
def merge_docx(
    docx_path: Annotated[str, typer.Argument(help="Reviewed .docx to merge.")],
    no_comments: Annotated[
        bool,
        typer.Option(
            "--no-comments", help="Don't write comments to the .tex."
        ),
    ] = False,
    log: Annotated[
        bool,
        typer.Option(
            "--log",
            "-l",
            help=(
                "Also keep the merge record in the project, under "
                ".calkit/latex/docx-merges, rather than only on this "
                "machine."
            ),
        ),
    ] = False,
) -> None:
    """Merge a reviewed Word document back into the LaTeX source.

    Accepted changes are applied. Tracked changes not yet accepted or
    rejected, and edits that no longer fit the source, are left alone with
    a warning: deal with them in Word and merge again. Comments become
    comment blocks above the paragraph; threads resolved in Word are
    marked resolved.
    """
    import dataclasses
    import datetime
    import difflib
    from typing import Any

    import calkit.docx
    import calkit.git
    from calkit.cli.core import warn
    from calkit.models.docx import LatexDocxMerge, LatexDocxMergeChange

    doc = calkit.docx.Document(docx_path)
    original = doc.read_original()
    if original is None:
        raise_error(
            f"{docx_path} was not exported by Calkit, or its metadata was "
            "stripped by another application"
        )
    if not os.path.isfile(original.source):
        raise_error(f"Source {original.source} does not exist")
    # Figures come from the pipeline, so a picture swapped or edited in
    # Word can't be merged
    # By content, since Word renumbers images when it saves
    media = doc.media_hashes
    changed = sorted(
        {n for n, h in media.items() if h not in original.media.values()}
        | {n for n, h in original.media.items() if h not in media.values()}
    )
    if changed:
        warn(
            "Figures were changed in Word and can't be merged; edit the "
            "pipeline instead: " + ", ".join(changed)
        )
    lines = calkit.latex.flatten(original.source)
    blks = calkit.latex.blocks(lines)
    path_for_hash = {
        calkit.latex.make_bookmark_name(p, 0).split("_")[1]: p
        for p in {ln.path for ln in lines}
    }
    edits: dict[str, list[tuple[int, int, list[str]]]] = {}
    changes: list[LatexDocxMergeChange] = []
    # Each block as edited so far, so edits to its pieces, e.g., a table's
    # cells, or its text and its math, all apply
    working: dict[int, calkit.latex.Block] = {}

    def update(blk: calkit.latex.Block, new_lines: list[str]) -> None:
        working[id(blk)] = dataclasses.replace(
            blk,
            lines=[
                calkit.latex.SourceLine(blk.path, blk.lineno + i, text)
                for i, text in enumerate(new_lines)
            ],
        )

    for para in doc.paragraphs:
        if para.bookmark is None or para.bookmark not in original.paragraphs:
            continue
        sent = original.paragraphs[para.bookmark]
        if para.text == sent:
            continue
        parts = para.bookmark.split("_")
        path, lineno = path_for_hash.get(parts[1], ""), int(parts[2])
        blk = calkit.latex.find_block(
            blks, path, lineno, sent
        ) or calkit.latex.find_block(blks, path, lineno, para.text)
        if blk is None:
            warn(f"Can't place an edit from {path}:{lineno}: {para.text[:60]}")
            changes.append(
                LatexDocxMergeChange(
                    path=path, lineno=lineno, status="unplaced"
                )
            )
            continue
        loc = f"{blk.path}:{blk.lineno}"
        if para.pending:
            warn(f"Tracked change at {loc} not yet accepted or rejected")
            changes.append(
                LatexDocxMergeChange(
                    path=blk.path,
                    lineno=blk.lineno,
                    status="pending",
                    author=", ".join(para.authors) or None,
                )
            )
            continue
        sent_tex = calkit.latex.from_word_text(sent)
        new_tex = calkit.latex.from_word_text(para.text)
        current = working.get(id(blk), blk)
        if calkit.latex.already_applied(current, sent_tex, new_tex):
            changes.append(
                LatexDocxMergeChange(
                    path=blk.path, lineno=blk.lineno, status="already-applied"
                )
            )
            continue
        new_lines = calkit.latex.apply_edit(current, sent_tex, new_tex)
        if new_lines == [
            ln.text.rstrip() for ln in current.lines if ln.text.strip()
        ]:
            changes.append(
                LatexDocxMergeChange(
                    path=blk.path, lineno=blk.lineno, status="already-applied"
                )
            )
            continue
        if new_lines is None:
            warn(
                f"Edit at {loc} touches markup; apply it by hand: {para.text[:60]}"
            )
            changes.append(
                LatexDocxMergeChange(
                    path=blk.path, lineno=blk.lineno, status="unplaced"
                )
            )
            continue
        update(blk, new_lines)
        changes.append(
            LatexDocxMergeChange(
                path=blk.path, lineno=blk.lineno, status="applied"
            )
        )
        typer.echo(f"Applied edit at {loc}")
    # Inline math edited in Word goes back through the LaTeX the converter
    # reads it as, to the same piece of the paragraph's math in the source.
    # An export from before that was kept has each lined up with the
    # source's math by order instead.
    m_omath = calkit.docx._tag(calkit.docx.M, "oMath")
    # Lined up by order only for Word's import, which converts the math as
    # this does, going by the export's record on this machine
    older_word_export = False
    if not original.kept_inline:
        for folder in (
            calkit.latex.LOCAL_DOCX_EXPORTS_DIR,
            calkit.latex.DOCX_EXPORTS_DIR,
        ):
            for record_path in glob.glob(
                os.path.join(folder, f"*-{original.id}.json")
            ):
                try:
                    with open(record_path, encoding="utf-8") as f:
                        exported = json.load(f)
                except (OSError, ValueError):
                    continue
                older_word_export |= exported.get("engine") == "word"
    with_math: list[
        tuple[calkit.docx.Paragraph, list[tuple[int, str]] | None, list[Any]]
    ] = [
        (
            para,
            original.inline.get(para.bookmark or ""),
            [c for c in para.element if c.tag == m_omath],
        )
        for para in doc.paragraphs
        if para.element is not None
        and (
            para.bookmark in original.inline
            or (older_word_export and para.bookmark in original.paragraphs)
        )
    ]
    with_math = [w for w in with_math if w[2]]
    all_math = [m for *_, math_els in with_math for m in math_els]
    if all_math and calkit.docx.find_pandoc() is None:
        warn(
            "Pandoc isn't installed, so edits to inline math aren't "
            "merged; run 'calkit install pandoc'"
        )
        with_math = []
    converted_source: dict[int, list[str | None]] = {}
    preamble = "\n".join(
        ln.text
        for ln in lines
        if re.match(
            r"\s*\\(newcommand|renewcommand|providecommand|"
            r"DeclareMathOperator|def)\b",
            ln.text,
        )
    )
    math_back: Iterator[str | None] = iter(
        calkit.docx.omml_to_latex(all_math) if with_math else []
    )
    for para, sent_maths, math_els in with_math:
        math_now = [next(math_back) for _ in math_els]
        assert para.bookmark is not None
        parts = para.bookmark.split("_")
        path, lineno = path_for_hash.get(parts[1], ""), int(parts[2])
        if sent_maths is None:
            sent = original.paragraphs.get(para.bookmark, "")
            blk = calkit.latex.find_block(
                blks, path, lineno, sent
            ) or calkit.latex.find_block(blks, path, lineno, para.text)
            if blk is None or blk.display:
                continue
            # The source's math as the converter reads it back, as the
            # export would have kept it
            if id(blk) not in converted_source:
                texs = [t for _, t, _ in blk.inline_math]
                converted_source[id(blk)] = (
                    calkit.docx.omml_to_latex(
                        [
                            m
                            for m in calkit.docx.latex_to_omml(
                                [f"${t}$" for t in texs], preamble
                            )
                            if m is not None
                        ]
                    )
                    if texs
                    else []
                )
            source_back = converted_source[id(blk)]
            matcher = difflib.SequenceMatcher(
                a=[
                    tuple(calkit.latex.math_tokens(t)) if t else None
                    for t in source_back
                ],
                b=[
                    tuple(calkit.latex.math_tokens(t)) if t else None
                    for t in math_now
                ],
                autojunk=False,
            )
            lined_up: dict[int, int] = {}
            for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
                    lined_up.update(zip(range(j1, j2), range(i1, i2)))
            keep = [j for j in range(len(math_now)) if j in lined_up]
            sent_maths = [
                (lined_up[j], source_back[lined_up[j]] or "") for j in keep
            ]
            math_now = [math_now[j] for j in keep]
            math_els = [math_els[j] for j in keep]
        edited_maths = [
            (k, sent_m, edited_m)
            for (k, sent_m), edited_m in zip(sent_maths, math_now)
            if edited_m is None
            or calkit.latex.math_tokens(edited_m)
            != calkit.latex.math_tokens(sent_m)
        ]
        if not edited_maths and len(math_els) == len(sent_maths):
            continue
        sent = original.paragraphs.get(para.bookmark, "")
        blk = calkit.latex.find_block(
            blks, path, lineno, sent
        ) or calkit.latex.find_block(blks, path, lineno, para.text)
        loc = f"{path}:{lineno}" if blk is None else f"{blk.path}:{blk.lineno}"
        if blk is None or len(math_els) != len(sent_maths):
            warn(
                f"Inline math was added or removed at {loc}; apply it by hand"
            )
            changes.append(
                LatexDocxMergeChange(
                    path=path, lineno=lineno, status="unplaced"
                )
            )
            continue
        if any(
            e.tag
            in (
                calkit.docx._tag(calkit.docx.W, "ins"),
                calkit.docx._tag(calkit.docx.W, "del"),
            )
            for m in math_els
            for e in m.iter()
        ):
            warn(f"Tracked change at {loc} not yet accepted or rejected")
            changes.append(
                LatexDocxMergeChange(
                    path=blk.path, lineno=blk.lineno, status="pending"
                )
            )
            continue
        current = working.get(id(blk), blk)
        src = "\n".join(ln.text for ln in current.lines)
        # The source's inline math in order, not counting any in comments
        math_spans = [
            m.span(1) if m.group(1) is not None else m.span(2)
            for m in calkit.latex._INLINE_MATH_RE.finditer(src)
            if not re.search(
                r"(?<!\\)%", src[src.rfind("\n", 0, m.start()) + 1 : m.start()]
            )
        ]
        for k, sent_m, edited_m in edited_maths:
            if edited_m is None or k >= len(math_spans):
                warn(f"Can't place an inline math edit at {loc}")
                changes.append(
                    LatexDocxMergeChange(
                        path=blk.path, lineno=blk.lineno, status="unplaced"
                    )
                )
                continue
            start, end = math_spans[k]
            math_piece = calkit.latex.Block(
                [calkit.latex.SourceLine(blk.path, blk.lineno, src[start:end])]
            )
            if calkit.latex.math_similarity(
                math_piece, edited_m
            ) > calkit.latex.math_similarity(math_piece, sent_m):
                changes.append(
                    LatexDocxMergeChange(
                        path=blk.path,
                        lineno=blk.lineno,
                        status="already-applied",
                    )
                )
                continue
            edited_piece = calkit.latex.apply_math_edit(
                math_piece, sent_m, edited_m
            )
            if edited_piece is None:
                warn(
                    f"Inline math edit at {loc} doesn't fit the source; "
                    f"apply it by hand: {' '.join(edited_m.split())}"
                )
                changes.append(
                    LatexDocxMergeChange(
                        path=blk.path, lineno=blk.lineno, status="unplaced"
                    )
                )
                continue
            edited_text = "\n".join(edited_piece)
            src = src[:start] + edited_text + src[end:]
            # Later pieces moved by the change in length
            shift = len(edited_text) - (end - start)
            math_spans = [
                (a + shift, b + shift) if a >= end else (a, b)
                for a, b in math_spans
            ]
            update(blk, src.split("\n"))
            current = working[id(blk)]
            changes.append(
                LatexDocxMergeChange(
                    path=blk.path, lineno=blk.lineno, status="applied"
                )
            )
            typer.echo(f"Applied inline math edit at {loc}")
    # Equations edited in Word go back through the LaTeX the converter
    # reads them as, applied to the source's own spelling; one that can't
    # be placed that way goes in as a comment on the equation
    eq_comments: list[tuple[calkit.latex.Block, calkit.latex.TexComment]] = []
    found = doc.equations(list(original.equations))
    if found and calkit.docx.find_pandoc() is None:
        warn(
            "Pandoc isn't installed, so edits to equations aren't merged; "
            "run 'calkit install pandoc'"
        )
    elif found:
        present = [m for m, _ in found.values() if m is not None]
        it = iter(calkit.docx.omml_to_latex(present))
        now = {
            n: (next(it) if m is not None else None, authors)
            for n, (m, authors) in found.items()
        }
        for name, (eq_tex, pending) in now.items():
            sent_eq = original.equations[name]
            if eq_tex is not None and calkit.latex.math_tokens(
                eq_tex
            ) == calkit.latex.math_tokens(sent_eq):
                continue
            parts = name.split("_")
            path, lineno = path_for_hash.get(parts[1], ""), int(parts[2])
            blk = calkit.latex.find_display(blks, path, lineno, sent_eq)
            if blk is None:
                warn(f"Can't place an equation edit from {path}:{lineno}")
                changes.append(
                    LatexDocxMergeChange(
                        path=path, lineno=lineno, status="unplaced"
                    )
                )
                continue
            loc = f"{blk.path}:{blk.lineno}"
            if pending is not None:
                warn(f"Tracked change at {loc} not yet accepted or rejected")
                changes.append(
                    LatexDocxMergeChange(
                        path=blk.path,
                        lineno=blk.lineno,
                        status="pending",
                        author=", ".join(pending) or None,
                    )
                )
                continue
            if eq_tex is None:
                warn(f"The equation at {loc} was removed in Word")
                changes.append(
                    LatexDocxMergeChange(
                        path=blk.path, lineno=blk.lineno, status="unplaced"
                    )
                )
                continue
            # Rows of one display are edited in turn on the same lines
            current = working.get(id(blk), blk)
            if calkit.latex.math_similarity(
                current, eq_tex
            ) > calkit.latex.math_similarity(current, sent_eq):
                changes.append(
                    LatexDocxMergeChange(
                        path=blk.path,
                        lineno=blk.lineno,
                        status="already-applied",
                    )
                )
                continue
            new_lines = calkit.latex.apply_math_edit(current, sent_eq, eq_tex)
            if new_lines is None:
                warn(f"Equation edit at {loc} goes in as a comment")
                eq_comments.append(
                    (
                        blk,
                        calkit.latex.TexComment(
                            [
                                calkit.latex.Entry(
                                    doc.last_modified_by or "Word",
                                    "Edited this equation to read: "
                                    + " ".join(eq_tex.split()),
                                )
                            ]
                        ),
                    )
                )
                changes.append(
                    LatexDocxMergeChange(
                        path=blk.path, lineno=blk.lineno, status="unplaced"
                    )
                )
                continue
            update(blk, new_lines)
            changes.append(
                LatexDocxMergeChange(
                    path=blk.path, lineno=blk.lineno, status="applied"
                )
            )
            typer.echo(f"Applied equation edit at {loc}")
    for blk in blks:
        if id(blk) in working:
            edits.setdefault(blk.path, []).append(
                (
                    blk.lineno,
                    len(blk.lines),
                    [ln.text for ln in working[id(blk)].lines],
                )
            )
    files = {
        p: Path(p).read_text(encoding="utf-8").split("\n")
        for p in {ln.path for ln in lines}
    }
    for path, updates in edits.items():
        for lineno, count, new_lines in sorted(updates, reverse=True):
            files[path][lineno - 1 : lineno - 1 + count] = new_lines
    added = updated = 0
    if not no_comments:
        # Threads keyed by root, anchored through the root's bookmark
        comments = doc.comments
        by_id = {c.para_id: c for c in comments}
        roots = [c for c in comments if not c.parent_id]
        # Resolve every thread to a block first, then edit each file from
        # the bottom up so earlier line numbers stay valid
        placed: list[tuple[calkit.latex.Block, calkit.latex.TexComment]] = []
        for root in roots:
            thread = [root] + [
                c
                for c in comments
                if c.parent_id and by_id.get(c.parent_id) is root
            ]
            tc = calkit.latex.TexComment(
                [
                    calkit.latex.Entry(
                        c.author, c.text, date=calkit.latex.word_date(c.date)
                    )
                    for c in thread
                ],
                highlight=root.highlight,
                highlight_occ=root.highlight_occ,
                resolved=root.done,
                assignee=root.assignee,
            )
            if root.bookmark is None:
                warn(
                    f"Comment by {root.author} has no anchor: {root.text[:60]}"
                )
                continue
            parts = root.bookmark.split("_")
            path, lineno = path_for_hash.get(parts[1], ""), int(parts[2])
            blk = calkit.latex.find_block(
                blks, path, lineno, original.paragraphs.get(root.bookmark, "")
            )
            if blk is None:
                warn(
                    f"Can't place a comment by {root.author}: {root.text[:60]}"
                )
                continue
            placed.append((blk, tc))
        placed += eq_comments
        for blk, tc in sorted(
            placed, key=lambda x: (x[0].path, x[0].lineno), reverse=True
        ):
            content = files[blk.path]
            at = blk.lineno
            existing = next(
                (
                    e
                    for e in calkit.latex.parse_comments(content, blk.path)
                    if e.author == tc.author and e.text == tc.text
                ),
                None,
            )
            if existing is not None:
                if (
                    existing.messages() == tc.messages()
                    and existing.resolved == tc.resolved
                    and tc.assignee in (None, existing.assignee)
                ):
                    continue
                tc.assignee = tc.assignee or existing.assignee
                # Word can't carry these, so they come from the source
                tc.id, tc.issue, tc.attrs = (
                    existing.id,
                    existing.issue,
                    existing.attrs,
                )
                # Word knows neither emails nor what the source already
                # recorded, so carry those over for unchanged messages
                known = {(e.author, e.text): e for e in existing.entries}
                for e in tc.entries:
                    old_e = known.get((e.author, e.text))
                    if old_e is not None:
                        e.email = old_e.email
                        e.date = old_e.date or e.date
                del content[
                    existing.lineno - 1 : existing.lineno - 1 + existing.nlines
                ]
                if existing.lineno < at:
                    at -= existing.nlines
            content[at - 1 : at - 1] = tc.render()
            added += existing is None
            updated += existing is not None
    for path, content in files.items():
        new = "\n".join(content)
        if new != Path(path).read_text(encoding="utf-8"):
            calkit.write_text(path, new)
    rev = None
    try:
        rev = calkit.git.get_repo().head.commit.hexsha
    except Exception:
        pass
    seen = {a for p in doc.paragraphs for a in p.authors}
    seen |= {c.author for c in doc.comments}
    record = LatexDocxMerge(
        export_id=original.id,
        created=datetime.datetime.now(datetime.timezone.utc),
        docx=Path(docx_path).as_posix(),
        rev=rev,
        authors=sorted(seen),
        last_modified_by=doc.last_modified_by,
        changes=changes,
        comments_added=added,
        comments_updated=updated,
        files={
            p: "md5:" + calkit.get_md5(p)
            for p in sorted(
                {ln.path for ln in lines} | {Path(docx_path).as_posix()}
            )
        },
    )
    stamp = (
        record.created.replace(tzinfo=None)
        .isoformat(timespec="seconds")
        .replace(":", "-")
    )
    calkit.ensure_local_dir()
    dirs = [calkit.latex.LOCAL_DOCX_MERGES_DIR]
    if log:
        dirs.append(calkit.latex.DOCX_MERGES_DIR)
    name = f"{stamp}-{original.id}"
    # Within the same second, e.g., merging the same file twice, a count
    # after the seconds keeps them in order
    n = 1
    while any(os.path.exists(os.path.join(d, name + ".json")) for d in dirs):
        n += 1
        name = f"{stamp}.{n}-{original.id}"
    for d in dirs:
        os.makedirs(d, exist_ok=True)
        with open(
            os.path.join(d, name + ".json"),
            "w",
            encoding="utf-8",
            newline="\n",
        ) as f:
            f.write(record.model_dump_json(indent=2))
    counts = {
        s: sum(1 for c in changes if c.status == s)
        for s in ("applied", "already-applied", "pending", "unplaced")
    }
    typer.echo(
        f"Applied {counts['applied']} edits ({counts['already-applied']} "
        f"already there, {counts['pending']} pending, {counts['unplaced']} "
        f"unplaced); {added} comments added, {updated} updated"
    )


comments_app = typer.Typer(no_args_is_help=True)
# Comments are the project's, so they're worked with like its other objects,
# e.g., 'calkit new comment'; these are kept for what already uses them
latex_app.add_typer(
    comments_app,
    name="comments",
    help="Work with review comments in LaTeX, Typst, or Markdown source.",
    hidden=True,
)

_ID_OPTION = typer.Option("--id", help="ID of the thread.")
_LINE_OPTION = typer.Option(
    "--line", "-l", help="Number of any line in the thread."
)


def comment_entry(
    text: str, author: str | None, email: str | None
) -> calkit.latex.Entry:
    """A message for a thread, by Git's user unless someone else is named."""
    import datetime

    import git

    if author is None:
        try:
            author = git.Git().config("--get", "user.name").strip()
            email = email or git.Git().config("--get", "user.email").strip()
        except git.GitCommandError:
            raise_error("Set --author, or Git's user.name")
    date = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    return calkit.latex.Entry(author, text, email or None, date)


def edit_comment(
    path: str | None,
    id: str | None,
    line: int | None,
    edit: Callable[[calkit.latex.TexComment], None] | None,
) -> calkit.latex.TexComment:
    """Apply an edit to one thread and write the file back, giving the
    thread an ID if it had none, or delete it without an edit.

    A thread found by its ID can be in any of the project's documents.
    """
    if (id is None) == (line is None):
        raise_error("Specify one of --id or --line")
    if path is None:
        if id is None:
            raise_error("Specify the file a --line is in")
        path = calkit.latex.find_comment_path(calkit.load_calkit_info(), id)
        if path is None:
            raise_error(f"No comment thread {id} in the project's documents")
    if not os.path.isfile(path):
        raise_error(f"{path} does not exist")
    lines = Path(path).read_text(encoding="utf-8").split("\n")
    tc = calkit.latex.find_comment(lines, id=id, lineno=line, path=path)
    if tc is None:
        raise_error(f"No comment thread in {path} at {id or line}")
    if edit is None:
        del lines[tc.lineno - 1 : tc.lineno - 1 + tc.nlines]
    else:
        edit(tc)
        tc.id = tc.id or calkit.latex.new_comment_id()
        calkit.latex.write_comment(lines, tc)
    calkit.write_text(path, "\n".join(lines))
    return tc


@comments_app.command(name="list")
def list_comments(
    tex_path: Annotated[str, typer.Argument()],
    unresolved: Annotated[bool, typer.Option("--unresolved", "-u")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Same as 'calkit list comments'."""
    from calkit.cli.list import list_comments

    list_comments(tex_path, unresolved=unresolved, as_json=as_json)


@comments_app.command(name="locate")
def locate_paragraph(
    tex_path: Annotated[
        str,
        typer.Argument(help="Document to search, including files it inputs."),
    ],
    text: Annotated[
        str | None,
        typer.Option(
            "--text", help="Rendered text, e.g., a line copied from the PDF."
        ),
    ] = None,
    path: Annotated[
        str | None,
        typer.Option("--path", help="File with the line to look up."),
    ] = None,
    line: Annotated[
        int | None,
        typer.Option("--line", "-l", help="Line to look up in --path."),
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
) -> None:
    """Find the paragraph some rendered text is in, or a source line is in.

    This is how a place in a PDF built without SyncTeX, or by someone else,
    can be matched to the source.
    """
    if (text is None) == (line is None):
        raise_error("Specify one of --text or --path and --line")
    if not os.path.isfile(tex_path):
        raise_error(f"{tex_path} does not exist")
    found = calkit.latex.locate_block(tex_path, text, path, line)
    if found is None:
        raise_error("No matching paragraph found")
    out = {
        "path": found.path,
        "line": found.lineno,
        "end_line": found.lines[-1].lineno,
        "text": found.text or calkit.latex.display_text(found),
    }
    if as_json:
        typer.echo(json.dumps(out, indent=2))
    else:
        typer.echo(f"{out['path']}:{out['line']}")


@comments_app.command(name="add")
def add_comment(
    tex_path: Annotated[str, typer.Argument()],
    line: Annotated[int, typer.Option("--line", "-l")],
    text: Annotated[str, typer.Option("--text", "-m")],
    highlight: Annotated[str | None, typer.Option("--highlight")] = None,
    occ: Annotated[int, typer.Option("--occ")] = 0,
    author: Annotated[str | None, typer.Option("--author")] = None,
    email: Annotated[str | None, typer.Option("--email")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Same as 'calkit new comment'."""
    from calkit.cli.new import new_comment

    new_comment(
        tex_path,
        text=text,
        line=line,
        highlight=highlight,
        occ=occ,
        author=author,
        email=email,
        as_json=as_json,
    )


@comments_app.command(name="reply")
def reply_to_comment(
    tex_path: Annotated[str, typer.Argument()],
    text: Annotated[str, typer.Option("--text", "-m")],
    id: Annotated[str | None, _ID_OPTION] = None,
    line: Annotated[int | None, _LINE_OPTION] = None,
    author: Annotated[str | None, typer.Option("--author")] = None,
    email: Annotated[str | None, typer.Option("--email")] = None,
) -> None:
    """Same as 'calkit update comment --reply'."""
    from calkit.cli.update import update_comment

    update_comment(
        tex_path, id=id, line=line, reply=text, author=author, email=email
    )


@comments_app.command(name="resolve")
def resolve_comment(
    tex_path: Annotated[str, typer.Argument()],
    id: Annotated[str | None, _ID_OPTION] = None,
    line: Annotated[int | None, _LINE_OPTION] = None,
) -> None:
    """Same as 'calkit update comment --resolve'."""
    from calkit.cli.update import update_comment

    update_comment(tex_path, id=id, line=line, resolve=True)


@comments_app.command(name="reopen")
def reopen_comment(
    tex_path: Annotated[str, typer.Argument()],
    id: Annotated[str | None, _ID_OPTION] = None,
    line: Annotated[int | None, _LINE_OPTION] = None,
) -> None:
    """Same as 'calkit update comment --reopen'."""
    from calkit.cli.update import update_comment

    update_comment(tex_path, id=id, line=line, reopen=True)


@comments_app.command(name="delete")
def delete_comment(
    tex_path: Annotated[str, typer.Argument()],
    id: Annotated[str | None, _ID_OPTION] = None,
    line: Annotated[int | None, _LINE_OPTION] = None,
) -> None:
    """Same as 'calkit delete comment'."""
    from calkit.cli.delete import delete_comment

    delete_comment(tex_path, id=id, line=line)

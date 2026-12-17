"""Notebooks CLI."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import pathlib
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import dotenv
import typer
from typing_extensions import Annotated

import calkit
import calkit.notebooks
from calkit.cli.core import raise_error, warn

notebooks_app = typer.Typer(no_args_is_help=True)


@notebooks_app.command("clean")
def clean_notebook_outputs(
    path: str,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Do not print output.")
    ] = False,
):
    """Clean notebook and place a copy in the cleaned notebooks directory.

    This can be useful to use as a preprocessing DVC stage to use a clean
    notebook as a dependency for a stage that caches and executed notebook.
    """
    if os.path.isabs(path):
        raise_error("Path must be relative")
    if not quiet:
        typer.echo(f"Cleaning notebook: {path}")
    try:
        calkit.notebooks.clean_notebook_outputs(path)
    except Exception as e:
        raise_error(str(e))


@notebooks_app.command("clean-all")
def clean_all_in_pipeline(
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Do not print output.")
    ] = False,
):
    """Clean all notebooks in the pipeline."""
    if not quiet:
        typer.echo("Cleaning all notebooks in pipeline")
    try:
        cleaned = calkit.notebooks.clean_all_in_pipeline()
        if not quiet:
            for path in cleaned:
                typer.echo(f"Cleaned: {path}")
    except Exception as e:
        raise_error(str(e))


def _parse_params(params: list[str]) -> dict[str, Any]:
    """Parse parameters from command line arguments."""
    parameters = {}
    for param in params:
        if "=" not in param:
            raise ValueError(f"Parameter must be in key=value format: {param}")
        key, value = param.split("=", 1)
        # Try to convert to appropriate types
        try:
            if "." in value:
                parameters[key] = float(value)
            elif value.isdigit() or (
                value.startswith("-") and value[1:].isdigit()
            ):
                parameters[key] = int(value)
            elif value.lower() in ("true", "false"):
                parameters[key] = value.lower() == "true"
            else:
                parameters[key] = value
        except ValueError:
            parameters[key] = value
    return parameters


def _check_ijulia_available(
    julia_version: str,
    env_dir: str,
) -> bool:
    ijulia_check_cmd = [
        calkit.julia.get_julia_exe(),
        f"+{julia_version}",
        "--project=" + env_dir,
        "-e",
        (
            "import Pkg; "
            "deps = Pkg.project().dependencies; "
            'if !haskey(deps, "IJulia"); '
            'println("IJulia is not in this Julia project environment."); '
            "exit(3); "
            "end"
        ),
    ]
    try:
        ijulia_check_cmd_checked = calkit.julia.check_version_in_command(
            ijulia_check_cmd
        )
    except Exception as e:
        raise_error(f"Failed to check Julia version: {e}")
        return False
    ijulia_check_cmd_checked = (
        calkit.julia.ensure_startup_file_disabled_in_command(
            ijulia_check_cmd_checked
        )
    )
    res = subprocess.run(
        ijulia_check_cmd_checked,
        capture_output=True,
        text=True,
    )
    return res.returncode == 0


def _sanitize_kernel_name_component(name: str, label: str) -> str:
    """Keep readable names while removing kernelspec-unfriendly characters."""
    sanitized = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("._-")
    if not sanitized:
        raise_error(
            f"{label} cannot be empty after sanitizing for kernel name"
        )
        return ""  # For typing analysis since raise_error exits
    return sanitized


@notebooks_app.command("check-kernel")
def check_env_kernel(
    env_name: Annotated[
        str,
        typer.Option(
            "--environment",
            "--env",
            "-e",
            help="Environment name in which to run the notebook.",
        ),
    ],
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check", help="Do not check environment before executing."
        ),
    ] = False,
    language: Annotated[
        str | None,
        typer.Option(
            "--language",
            "-l",
            help=(
                "Notebook language; if 'matlab', MATLAB kernel must be "
                "available in environment."
            ),
        ),
    ] = None,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output result as JSON."),
    ] = False,
    auto_add_deps: Annotated[
        bool,
        typer.Option(
            "--auto-add-deps",
            help=(
                "Automatically install missing kernel dependencies "
                "(e.g., IJulia for Julia environments)."
            ),
        ),
    ] = False,
) -> tuple[str, str]:
    """Check that an environment has a registered Jupyter kernel."""
    from calkit.cli.check import check_environment
    from calkit.cli.main import run_in_env
    from calkit.cli.update import update_environment
    from calkit.environments import get_composed_env_vars, language_from_env

    @contextlib.contextmanager
    def send_stdout_to_stderr() -> Iterator[None]:
        # What's run prints to stdout, where only the JSON belongs, and child
        # processes inherit the file descriptor rather than sys.stdout
        if not json_output:
            yield
            return
        sys.stdout.flush()
        stdout_fd = os.dup(1)
        os.dup2(2, 1)
        try:
            yield
        finally:
            sys.stdout.flush()
            os.dup2(stdout_fd, 1)
            os.close(stdout_fd)

    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    if env_name not in envs:
        raise_error(f"No environment '{env_name}' defined for this project")
    env = envs[env_name]
    # Detect language from environment
    if language is None:
        language = language_from_env(env) or "python"
    # A kernel an editor starts doesn't go through Calkit, so its spec gives
    # it the environments composed into this one, ahead of the editor's PATH,
    # but not what the project sets, which the spec's values would override
    try:
        with send_stdout_to_stderr():
            kernel_env_vars = get_composed_env_vars(
                env_name,
                env,
                envs,
                verbose=verbose,
                env_vars={"PATH": "${PATH}"},
            )
    except (ValueError, RuntimeError, OSError) as e:
        raise_error(str(e))
    if kernel_env_vars is not None:
        project_env_var_names = {
            *(ck_info.get("env_vars") or {}),
            *dotenv.dotenv_values(".env"),
        }
        kernel_env_vars = {
            k: v
            for k, v in kernel_env_vars.items()
            if k not in project_env_var_names
        }
    project_name = calkit.detect_project_name(prepend_owner=False)
    if not project_name:
        raise_error("Project name cannot be empty")
    kernel_name = (
        f"{_sanitize_kernel_name_component(project_name, 'Project name')}"
        f".{_sanitize_kernel_name_component(env_name, 'Environment name')}"
    )
    display_name = f"{project_name}: {env_name}"
    if verbose and not json_output:
        typer.echo(f"Using kernel name: {kernel_name}")
        typer.echo(f"Using display name: {display_name}")
    if language == "python":
        cmd = [
            "python",
            "-m",
            "ipykernel",
            "install",
            "--user",
            "--name",
            kernel_name,
            "--display-name",
            display_name,
        ]
        with send_stdout_to_stderr():
            run_in_env(
                cmd=cmd,
                env_name=env_name,
                no_check=no_check,
                verbose=verbose and not json_output,
                relaxed_check=True,
            )
    elif language == "r":
        cmd = [
            "Rscript",
            "-e",
            (
                "IRkernel::installspec("
                f'"{kernel_name}", displayname = "{display_name}", user = TRUE)'
            ),
        ]
        with send_stdout_to_stderr():
            run_in_env(
                cmd=cmd,
                env_name=env_name,
                no_check=no_check,
                verbose=verbose,
                relaxed_check=True,
            )
    elif language == "julia":
        if not no_check:
            with send_stdout_to_stderr():
                check_environment(env_name=env_name, verbose=verbose)
        env_path = env.get("path")
        julia_version = env.get("julia")
        env_fname = os.path.basename(env_path)
        if not env_fname == "Project.toml":
            raise_error(
                "Julia environments require a path pointing to Project.toml"
            )
        env_dir = os.path.dirname(env_path)
        if not env_dir:
            env_dir = "."
        env_dir_abs = os.path.abspath(env_dir)
        # In reproducible Julia environments we disable global package loading,
        # so IJulia must exist in the project environment itself.
        ijulia_ok = _check_ijulia_available(
            julia_version=julia_version,
            env_dir=env_dir,
        )
        if not ijulia_ok:
            should_install = auto_add_deps
            if not should_install and sys.stdin.isatty() and not json_output:
                should_install = typer.confirm(
                    (
                        "IJulia is not installed in this Julia environment. "
                        "Install now with "
                        f"'calkit update env --name {env_name} --add IJulia'?"
                    ),
                    default=True,
                )
            if not should_install:
                raise_error(
                    "IJulia is not installed in this Julia environment. "
                    "Install it and retry, or pass --auto-add-deps to "
                    "install automatically."
                )
            try:
                with send_stdout_to_stderr():
                    update_environment(
                        env_name=env_name, add_packages=["IJulia"]
                    )
            except Exception as e:
                raise_error(f"Failed to install IJulia: {e}")
            ijulia_ok = _check_ijulia_available(
                julia_version=julia_version,
                env_dir=env_dir,
            )
            if not ijulia_ok:
                raise_error(
                    "IJulia installation completed but the dependency check "
                    "still failed."
                )
        # Don't include version in display_name; IJulia appends it automatically
        # Escape interpolated values for the Julia string literals---notably the
        # Windows project path, whose backslashes are otherwise read as invalid
        # unicode escapes.
        esc = calkit.julia.escape_string
        kernel_env = {"JULIA_LOAD_PATH": calkit.julia.load_path()} | (
            kernel_env_vars or {}
        )
        julia_cmd = (
            "import IJulia;"
            "kp=IJulia.installkernel("
            f'"{esc(kernel_name)}",'
            f'"--project={esc(env_dir_abs)}",'
            '"--startup-file=no",'
            f'displayname="{esc(display_name)}",'
            "env=Dict("
            + ",".join(
                f'"{esc(k)}" => "{esc(v)}"' for k, v in kernel_env.items()
            )
            + ")"
            ");"
            "println(kp);"
        )
        cmd = [
            calkit.julia.get_julia_exe(),
            f"+{julia_version}",
            "--project=" + env_dir,
            "-e",
            julia_cmd,
        ]
        try:
            cmd = calkit.julia.check_version_in_command(cmd)
        except Exception as e:
            raise_error(f"Failed to check Julia version: {e}")
        cmd = calkit.julia.ensure_startup_file_disabled_in_command(cmd)
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise_error(f"Failed to create kernel:\n{res.stderr}")
        kernel_path = res.stdout.strip()
        kernel_name = os.path.basename(kernel_path)
        # Update display_name to include version for matching in VS Code
        # The kernel name format is like: project_-env-X.Y or project_-env-X.Y.Z
        # Extract version from kernel_name or use julia_version
        display_name = f"{display_name} {julia_version}"
        if not json_output:
            typer.echo(
                f"Registered IJulia kernel '{kernel_name}' at: {kernel_path}"
            )
    else:
        raise_error(f"{language} not supported")
        return "", ""  # For typing analysis since raise_error exits
    # IJulia took them, but others go into the spec installed for this user,
    # since a shell between here and the installer could expand ${PATH}
    if kernel_env_vars and language != "julia":
        from jupyter_core.paths import jupyter_data_dir

        spec_fpath = os.path.join(
            jupyter_data_dir(), "kernels", kernel_name.lower(), "kernel.json"
        )
        if not os.path.isfile(spec_fpath):
            raise_error(
                f"Kernel '{kernel_name}' isn't in {jupyter_data_dir()}, so "
                "it can't get the environments in 'with'"
            )
        with open(spec_fpath, encoding="utf-8") as f:
            spec = json.load(f)
        spec["env"] = spec.get("env", {}) | kernel_env_vars
        tmp_fpath = f"{spec_fpath}.{os.getpid()}.tmp"
        with open(tmp_fpath, "w", encoding="utf-8") as f:
            json.dump(spec, f, indent=1)
        os.replace(tmp_fpath, spec_fpath)
    # Output result
    if json_output:
        result = {
            "kernel_name": kernel_name,
            "display_name": display_name,
        }
        # The environment's Python, which an editor's list of kernels names
        # it by, so it can be told from another environment named alike
        if language == "python":
            from jupyter_core.paths import jupyter_data_dir

            spec_fpath = os.path.join(
                jupyter_data_dir(),
                "kernels",
                kernel_name.lower(),
                "kernel.json",
            )
            if os.path.isfile(spec_fpath):
                with open(spec_fpath, encoding="utf-8") as f:
                    argv = json.load(f).get("argv") or []
                if argv:
                    result["python"] = argv[0]
        typer.echo(json.dumps(result))
    return kernel_name, display_name


@notebooks_app.command("exec", help="Alias for 'execute'.")
@notebooks_app.command("execute")
def execute_notebook(
    path: str,
    env_name: Annotated[
        str | None,
        typer.Option(
            "--environment",
            "-e",
            help=(
                "Name or path to the spec of the environment in which "
                "to run the notebook."
            ),
        ),
    ] = None,
    to: Annotated[
        list[str],
        typer.Option("--to", help="Output format ('html' or 'notebook')."),
    ] = ["notebook"],
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check", help="Do not check environment before executing."
        ),
    ] = False,
    params: Annotated[
        list[str],
        typer.Option(
            "--param",
            "-p",
            help="Parameter to pass to the notebook in key=value format.",
        ),
    ] = [],
    params_json: Annotated[
        str | None,
        typer.Option(
            "--params-json",
            "-j",
            help=(
                "JSON string to parse as parameters to pass to the notebook."
            ),
        ),
    ] = None,
    params_base64: Annotated[
        str | None,
        typer.Option(
            "--params-base64",
            "-b",
            help=(
                "Base64-encoded JSON string to parse as parameters to pass to "
                "the notebook."
            ),
        ),
    ] = None,
    language: Annotated[
        str | None,
        typer.Option(
            "--language",
            "-l",
            help=(
                "Notebook language; if 'matlab', MATLAB kernel must be "
                "available in environment."
            ),
        ),
    ] = None,
    no_replace: Annotated[
        bool,
        typer.Option(
            "--no-replace",
            help="Do not replace notebook outputs from executed version.",
        ),
    ] = False,
    cell_outputs: Annotated[
        list[str],
        typer.Option(
            "--output",
            "-o",
            help=(
                "Value, figure, or table to save after a cell runs, e.g., "
                "'kind=value,cell_id=3f9a1c2e,variable_name=k' or "
                "'kind=figure,cell_id=8b77d0aa,variable_name=fig,"
                "output_path=figures/fit.pdf'. Can be repeated."
            ),
        ),
    ] = [],
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
):
    """Execute notebook and place a copy in the relevant directory.

    This can be useful to use as a preprocessing DVC stage to use a clean
    notebook as a dependency for a stage that caches and executed notebook.
    """
    import shutil

    import papermill

    import calkit.tables
    from calkit.cli.main import run_in_env
    from calkit.detect import language_from_notebook
    from calkit.environments import (
        env_from_name_or_path,
        env_from_notebook_path,
        language_from_env,
    )
    from calkit.models.pipeline import NotebookCellOutput

    def from_kernel(p: str) -> str:
        """A path as the kernel, running in the notebook's folder, finds
        it.
        """
        return Path(os.path.relpath(p, notebook_dir or ".")).as_posix()

    def strip_failed_capture_cells() -> str | None:
        """Take the cells added to save cell outputs out of the executed
        notebook of a failed run, returning why one couldn't be saved, if
        that's why it failed.
        """
        if not outputs or not os.path.isfile(fpath_out_exec):
            return None
        with open(fpath_out_exec, encoding="utf-8") as f:
            failed_nb = json.load(f)
        reasons = [
            str(out.get("evalue")).removeprefix("Calkit: ")
            for cell in failed_nb.get("cells") or []
            for out in cell.get("outputs") or []
            if out.get("output_type") == "error"
            and str(out.get("evalue")).startswith("Calkit: ")
        ]
        with open(fpath_out_exec, "w", encoding="utf-8", newline="\n") as f:
            json.dump(
                calkit.notebooks.remove_capture_cells(failed_nb), f, indent=1
            )
        return reasons[0] if reasons else None

    def save_cell_outputs() -> None:
        """Take the cells added to save cell outputs out of the executed
        notebook, and save what they couldn't, from scratch, where they
        go.
        """
        with open(fpath_out_exec, encoding="utf-8") as f:
            executed = json.load(f)
        with open(fpath_out_exec, "w", encoding="utf-8", newline="\n") as f:
            json.dump(
                calkit.notebooks.remove_capture_cells(executed), f, indent=1
            )
        saved = []
        if any(o.kind == "value" for o in outputs):
            os.makedirs(os.path.dirname(values_path), exist_ok=True)
            shutil.move(os.path.join(scratch_dir, "values.json"), values_path)
            saved.append(values_path)
        for i, o in enumerate(outputs):
            if o.kind == "value" or o.output_path is None:
                continue
            if o.kind == "table":
                with open(
                    os.path.join(scratch_dir, "tables", f"{i}.json"),
                    encoding="utf-8",
                ) as f:
                    table = json.load(f)
                calkit.tables.write_table(o.output_path, table, o.format)
            elif o.variable_name is None and not os.path.isfile(
                os.path.join(scratch_dir, "tables", f"{i}.figure")
            ):
                try:
                    image = calkit.notebooks.get_cell_image(
                        executed,
                        str(o.cell_id),
                        os.path.splitext(o.output_path)[1],
                    )
                except ValueError as e:
                    raise_error(f"Can't save {o.output_path}: {e}")
                os.makedirs(
                    os.path.dirname(o.output_path) or ".", exist_ok=True
                )
                with open(o.output_path, "wb") as f:
                    f.write(image)
            elif not os.path.isfile(o.output_path):
                raise_error(
                    f"{o.output_path} wasn't saved from '{o.variable_name}' after "
                    f"cell {o.cell_id}"
                )
            saved.append(o.output_path)
        typer.echo("Saved " + ", ".join(dict.fromkeys(saved)))

    if os.path.isabs(path):
        raise ValueError("Path must be relative")
    try:
        outputs = [NotebookCellOutput.from_arg(a) for a in cell_outputs]
    except ValueError as e:
        raise_error(f"Invalid output: {e}")
    # Detect environment
    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    if env_name is not None:
        res = env_from_name_or_path(env_name, ck_info=ck_info)
        env = res.env
        env_name = res.name
    else:
        try:
            res = env_from_notebook_path(path, ck_info=ck_info)
            typer.echo(
                f"Detected environment '{res.name}' for notebook '{path}'"
            )
            env = res.env
            env_name = res.name
        except Exception:
            raise_error(f"Could not detect environment for notebook: {path}")
            return  # For typing analysis since raise_error exits
    if not res.exists:
        # Create this environment and write it to file
        envs[res.name] = res.env
        ck_info["environments"] = envs
        calkit.save_calkit_info(ck_info)
    # Detect language from environment
    if language is None:
        detected_language = language_from_notebook(path)
        if detected_language is not None:
            language = detected_language
        else:
            env = envs[env_name]
            language = language_from_env(env) or "python"
        typer.echo(f"Using {language} as notebook language")
    # First, ensure the specified environment has a kernel we can use
    # We need to check the environment type and create the kernel if needed
    docker_env = env.get("kind") == "docker"
    if docker_env:
        # Docker environments run the kernel inside the container, so there is
        # no host kernel to register. Use the container's own kernel (default
        # 'python3', overridable with the env's 'jupyter_kernel' key) and
        # execute with Papermill inside the container further below.
        kernel_name = env.get("jupyter_kernel") or {"r": "ir"}.get(
            language.lower(), "python3"
        )
        display_name = kernel_name
    elif language.lower() in ["python", "julia", "r"]:
        kernel_name, display_name = check_env_kernel(
            env_name=env_name,
            no_check=no_check,
            verbose=verbose,
            language=language.lower(),
        )
    elif language.lower() == "matlab":
        kernel_name = "jupyter_matlab_kernel"
        display_name = "MATLAB"
    else:
        raise ValueError(
            "Language must be one of 'python', 'matlab', 'julia', or 'r'"
        )
    # Try to set kernelspec metadata so execution uses the expected kernel.
    # Always read/write as UTF-8: notebooks routinely contain non-ASCII (e.g.,
    # Greek letters such as "ν" in code), and on Windows the default open()
    # encoding is cp1252, which mangles UTF-8 content into mojibake ("ν" ->
    # "Î½") and breaks execution.
    try:
        with open(path, "r", encoding="utf-8") as f:
            nb_json = json.load(f)
        metadata = nb_json.setdefault("metadata", {})
        kernelspec = metadata.setdefault("kernelspec", {})
        kernelspec["name"] = kernel_name
        kernelspec["display_name"] = display_name
        kernelspec["language"] = language.lower()
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(nb_json, f, indent=1)
    except Exception as e:
        if verbose:
            warn(f"Warning: failed to set kernelspec metadata: {e}")
    if outputs and language.lower() != "python":
        raise_error("Cell outputs can only be saved from Python notebooks")
    # We can't handle parameters unless language is Python, Julia, or R
    if language.lower() not in ["python", "julia", "r"]:
        if params or params_json is not None or params_base64 is not None:
            raise_error(
                "Parameters can only be passed to Python, Julia, or R "
                "notebooks"
            )
    # Parse parameters
    if params:
        try:
            parsed_params = _parse_params(params)
        except ValueError as e:
            raise_error(str(e))
    else:
        parsed_params = {}
    # Parse JSON parameters
    if params_json is not None:
        parsed_params_json = json.loads(params_json)
        parsed_params |= parsed_params_json
    # Parse base64 parameters
    if params_base64 is not None:
        try:
            decoded_json = base64.b64decode(params_base64).decode("utf-8")
            parsed_params |= json.loads(decoded_json)
        except Exception as e:
            raise_error(f"Failed to parse base64 parameters: {e}")
    # Next, always execute the notebook and save as ipynb
    fpath_out_exec = calkit.notebooks.get_executed_notebook_path(
        notebook_path=path,
        to="notebook",
        as_posix=True,
        parameters=parsed_params,
    )
    folder = os.path.dirname(fpath_out_exec)
    os.makedirs(folder, exist_ok=True)
    notebook_dir = os.path.dirname(path) or None
    if verbose:
        typer.echo(f"Executing notebook {path} with params: {parsed_params}")
        typer.echo(f"Using kernel: {kernel_name}")
        typer.echo(f"Running with cwd: {notebook_dir}")
        typer.echo(f"Output will be saved to: {fpath_out_exec}")
    # Cell outputs are saved by cells added to a copy of the notebook, which
    # is what runs, writing into a scratch folder beside the values file
    input_path = path
    values_path = calkit.notebooks.get_notebook_values_path(
        path, parameters=parsed_params
    )
    scratch_dir = os.path.join(os.path.dirname(values_path), "_saving")
    if outputs:
        with open(path, encoding="utf-8") as f:
            source_nb = json.load(f)
        if calkit.notebooks.has_ordinal_cell_ids(source_nb):
            warn(
                f"{path}'s cell IDs look renumbered by nbstripout, so "
                "outputs may be saved after the wrong cell (install "
                "nbstripout with --keep-id)"
            )
        try:
            capture_nb = calkit.notebooks.add_capture_cells(
                source_nb,
                outputs=[
                    o.model_dump()
                    | {
                        "output_path": (
                            from_kernel(o.output_path)
                            if o.kind == "figure" and o.output_path is not None
                            else o.output_path
                        )
                    }
                    for o in outputs
                ],
                values_path=from_kernel(
                    os.path.join(scratch_dir, "values.json")
                ),
                tables_dir=from_kernel(os.path.join(scratch_dir, "tables")),
            )
        except ValueError as e:
            raise_error(f"{e}; add its outputs again")
        if os.path.isdir(scratch_dir):
            shutil.rmtree(scratch_dir)
        os.makedirs(scratch_dir)
        input_path = Path(os.path.join(scratch_dir, "input.ipynb")).as_posix()
        with open(input_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(capture_nb, f, indent=1)
        # Each figure and table is written again, so a stale one isn't kept
        for o in outputs:
            if o.output_path is not None and os.path.isfile(o.output_path):
                os.remove(o.output_path)
    # Whatever happens, the scratch folder for cell outputs is removed
    # Matplotlib puts the time in PDFs otherwise, so reruns would differ
    date_env_vars = (
        calkit.core.get_output_date_env_vars()
        if language.lower() == "python"
        else {}
    )
    os.environ.update(date_env_vars)
    try:
        # If this is a Python, Julia, or R notebook, we can use Papermill.
        # If it's a MATLAB notebook, we need to use the MATLAB kernel inside the
        # specified environment.
        # Exception: If the environment is a Docker environment, we run Papermill
        # inside the container so the kernel (which lives in the image) and
        # Papermill share a process namespace---this avoids registering a host
        # kernel and cross-container networking entirely
        if docker_env:
            # run_in_env mounts the project at the working directory and applies
            # the env's user/platform/args, so we only need to invoke Papermill
            # ipykernel is in the image, but Papermill may not be, so install it
            # on demand (warning the user) before executing. We install into a
            # writable temp dir on PYTHONPATH rather than the image's site-packages:
            # run_in_env maps the host user into the container, so writing to the
            # system location is typically denied, but /tmp is world-writable
            pm_target = "/tmp/calkit-papermill"
            pythonpath = f"PYTHONPATH={pm_target}"
            pm_cmd = [
                pythonpath,
                "python",
                "-c",
                "import papermill",
                "2>/dev/null",
                "||",
                "(",
                "echo",
                "papermill not found in image; installing it with pip...",
                "&&",
                "python",
                "-m",
                "pip",
                "install",
                "-q",
                "--target",
                pm_target,
                "papermill",
                ")",
                "&&",
                pythonpath,
                "python",
                "-m",
                "papermill",
                input_path,
                fpath_out_exec,
                "-k",
                kernel_name,
                "--log-output",
            ]
            if notebook_dir:
                pm_cmd += ["--cwd", notebook_dir]
            if parsed_params:
                # JSON is valid YAML, so pass parameters as base64-encoded JSON to
                # avoid shell-quoting issues across the container boundary
                params_b64 = base64.b64encode(
                    json.dumps(parsed_params).encode()
                ).decode()
                pm_cmd += ["-b", params_b64]
            try:
                run_in_env(
                    pm_cmd,
                    env_name=env_name,
                    env_var=[f"{k}={v}" for k, v in date_env_vars.items()],
                    no_check=no_check,
                    verbose=verbose,
                )
            except (typer.Exit, SystemExit, subprocess.CalledProcessError):
                reason = strip_failed_capture_cells()
                if reason is not None:
                    raise_error(reason)
                raise
        elif language.lower() in ["python", "julia", "r"]:
            # The kernel inherits this process's environmental variables, so
            # it gets the programs of environments composed into its own while
            # it runs, and what the project sets wins
            try:
                composed = calkit.environments.get_composed_env_vars(
                    env_name,
                    env,
                    envs,
                    keep=[
                        *(ck_info.get("env_vars") or {}),
                        *dotenv.dotenv_values(".env"),
                    ],
                    verbose=verbose,
                )
            except (ValueError, RuntimeError, OSError) as e:
                raise_error(str(e))
            saved_env_vars = dict(os.environ)
            if composed is not None:
                os.environ.clear()
                os.environ.update(composed)
            try:
                papermill.execute_notebook(
                    input_path=input_path,
                    output_path=fpath_out_exec,
                    kernel_name=kernel_name,
                    log_output=True,
                    parameters=parsed_params,
                    cwd=notebook_dir,
                )
            except papermill.PapermillExecutionError:
                # A cell output that couldn't be saved says why, without the
                # traceback through Calkit's own cell
                reason = strip_failed_capture_cells()
                if reason is not None:
                    raise_error(reason)
                raise
            finally:
                os.environ.clear()
                os.environ.update(saved_env_vars)
        elif language.lower() == "matlab":
            # Use nbconvert to execute the notebook with the MATLAB kernel
            cmd = [
                "python",
                "-m",
                "jupyter",
                "nbconvert",
                "--to",
                "notebook",
                "--execute",
                f"--ExecutePreprocessor.kernel_name={kernel_name}",
                "--output",
                fpath_out_exec,
                path,
            ]
            run_in_env(
                cmd, env_name=env_name, no_check=no_check, verbose=verbose
            )
        if outputs:
            save_cell_outputs()
    finally:
        if outputs:
            shutil.rmtree(scratch_dir, ignore_errors=True)
    if not no_replace:
        # Replace original notebook outputs with those from executed version
        with open(fpath_out_exec, "r", encoding="utf-8") as f:
            executed_nb = json.load(f)
        with open(path, "r", encoding="utf-8") as f:
            original_nb = json.load(f)
        for orig_cell, exec_cell in zip(
            original_nb.get("cells", []), executed_nb.get("cells", [])
        ):
            if "outputs" in orig_cell and "outputs" in exec_cell:
                orig_cell["outputs"] = exec_cell["outputs"]
            if (
                "execution_count" in orig_cell
                and "execution_count" in exec_cell
            ):
                orig_cell["execution_count"] = exec_cell["execution_count"]
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(original_nb, f, indent=1)
    for to_fmt in to:
        if to_fmt != "notebook":
            try:
                fpath_out = calkit.notebooks.get_executed_notebook_path(
                    notebook_path=path,
                    to=to_fmt,  # type: ignore
                    parameters=parsed_params,
                )
            except ValueError:
                raise_error(f"Invalid output format: '{to_fmt}'")
            folder = os.path.dirname(fpath_out)
            os.makedirs(folder, exist_ok=True)
            fname_out = os.path.basename(fpath_out)
            # Now convert without executing or checking the environment
            cmd = [
                sys.executable,
                "-m",
                "jupyter",
                "nbconvert",
                fpath_out_exec,
                "--to",
                to_fmt,
                "--output-dir",
                Path(folder).as_posix(),
                "--output",
                fname_out,
            ]
            typer.echo(f"Exporting {to_fmt}")
            p = subprocess.run(cmd)
            if p.returncode != 0:
                raise_error(f"nbconvert failed for format '{to_fmt}'")


def _pyodide_provided_packages() -> set[str]:
    """Return the packages Pyodide ships, per marimo's lock file.

    These are binary builds pinned by the runtime, so their versions come
    from Pyodide rather than from the project's environment. Fetched from
    the same URL marimo's exported apps read at load time.

    A failure here returns an empty set, so nothing gets pinned rather than
    pinned wrongly -- a missing pin is a lost record, a wrong one is a
    version that never runs.
    """
    import json

    import requests

    import calkit

    cache_path = (
        pathlib.Path(calkit.ensure_local_dir())
        / "marimo"
        / "pyodide-lock.json"
    )
    url = "https://wasm.marimo.app/pyodide-lock.json"
    try:
        resp = requests.get(url, timeout=20)
        resp.raise_for_status()
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(resp.text)
        lock = resp.json()
    except Exception as e:
        # Fall back to a previous fetch so an offline build still splits
        # pinnable packages from Pyodide's correctly
        if cache_path.is_file():
            warn(f"Using cached Pyodide lock ({e})")
            lock = json.loads(cache_path.read_text())
        else:
            warn(
                f"Could not read Pyodide lock, so nothing will be pinned: {e}"
            )
            return set()
    return {
        name.lower().replace("_", "-") for name in lock.get("packages", {})
    }


@notebooks_app.command("add-output")
def add_cell_output(
    path: Annotated[str, typer.Argument(help="Path to the notebook.")],
    kind: Annotated[
        str,
        typer.Argument(help="Kind: 'value', 'figure', or 'table'."),
    ],
    cell_id: Annotated[
        str | None,
        typer.Option("--cell-id", help="ID of cell to save after."),
    ] = None,
    cell_index: Annotated[
        int | None,
        typer.Option(
            "--cell-index",
            help="Index of cell to save after, starting at 0 (adds cell IDs "
            "if the notebook has none).",
        ),
    ] = None,
    variable_names: Annotated[
        list[str] | None,
        typer.Option(
            "--variable-name",
            "-v",
            help="Variable to save (can be repeated for values). If not "
            "given, saves what the cell displays, e.g., a plot or df.head().",
        ),
    ] = None,
    output_path: Annotated[
        str | None,
        typer.Option(
            "--output-path",
            "-o",
            help="Figure or table path, e.g., figures/fit.pdf or "
            "tables/rates.tex.",
        ),
    ] = None,
    number_format: Annotated[
        str | None,
        typer.Option(
            "--format", help="Number format for tables, e.g., '.3f'."
        ),
    ] = None,
    stage: Annotated[
        str | None,
        typer.Option(
            "--stage", help="Stage name, if several run the notebook."
        ),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the result as JSON.")
    ] = False,
) -> None:
    """Save a value, figure, or table from a cell each time the pipeline
    runs the notebook.
    """
    names = variable_names or []
    if len(names) > 1 and kind != "value":
        raise_error(f"A {kind} is saved from one variable")
    # What the cell shows, if no variable is named
    saved_from: list[str | None] = [*names] or [None]
    try:
        added = calkit.notebooks.add_cell_outputs(
            path,
            [
                {
                    "kind": kind,
                    "cell_id": cell_id,
                    "variable_name": name,
                    "output_path": output_path,
                    "format": number_format,
                }
                for name in saved_from
            ],
            stage=stage,
            cell_index=cell_index,
        )
    except ValueError as e:
        raise_error(str(e))
        raise
    if json_output:
        typer.echo(json.dumps(added))
        return
    if added["warning"]:
        warn(added["warning"])
    saved = output_path or ", ".join(names)
    typer.echo(
        f"Saving {saved} from {path} when stage '{added['stage']}' runs"
    )
    for citation in added["citations"]:
        typer.echo(f"Cite with {citation} once it runs")


@notebooks_app.command("remove-output")
def remove_cell_output(
    path: Annotated[str, typer.Argument(help="Path to the notebook.")],
    variable_name: Annotated[
        str | None,
        typer.Option(
            "--variable-name", "-v", help="Value to stop saving, by name."
        ),
    ] = None,
    output_path: Annotated[
        str | None,
        typer.Option(
            "--output-path", "-o", help="Figure or table to stop saving."
        ),
    ] = None,
    cell_id: Annotated[
        str | None,
        typer.Option(
            "--cell-id", help="Stop saving everything after this cell."
        ),
    ] = None,
    stage: Annotated[
        str | None,
        typer.Option(
            "--stage", help="Stage name, if several run the notebook."
        ),
    ] = None,
) -> None:
    """Stop saving a value, figure, or table from a notebook's cell."""
    try:
        n_removed = calkit.notebooks.remove_cell_outputs(
            path,
            variable_name=variable_name,
            output_path=output_path,
            cell_id=cell_id,
            stage=stage,
        )
    except ValueError as e:
        raise_error(str(e))
        raise
    plural = "s" if n_removed != 1 else ""
    typer.echo(f"Stopped saving {n_removed} cell output{plural} from {path}")


@notebooks_app.command("outputs")
def list_cell_outputs(
    path: Annotated[str, typer.Argument(help="Path to the notebook.")],
    json_output: Annotated[
        bool, typer.Option("--json", help="Print them as JSON.")
    ] = False,
) -> None:
    """List values, figures, and tables saved from a notebook's cells, and
    how to cite each.
    """
    described = calkit.notebooks.list_cell_outputs(path)
    if json_output:
        typer.echo(json.dumps(described))
        return
    if not described:
        typer.echo(f"No cell outputs in {path}")
        return
    for item in described:
        where = (
            f"cell {item['cell_index'] + 1}"
            if item["cell_index"] is not None
            else (
                f"missing cell {item['cell_id']}" if item["cell_id"] else "end"
            )
        )
        text = f"{item['kind']} {item['output_path'] or item['variable_name']}"
        if "saved_value" in item:
            text += f" = {json.dumps(item['saved_value'])}"
        typer.echo(f"{text} ({where})")
        if item["citation"]:
            typer.echo(f"  {item['citation']}")


def get_inline_python_path(path: str, verbose: bool = False) -> str:
    """Sync the environment a notebook declares in its ``# /// script``
    block to its lock, and return its Python.
    """
    from calkit.environments.inline import get_lock_path

    sync_cmd = ["uv", "sync", "--locked", "--script", path]
    find_cmd = ["uv", "python", "find", "--script", path]
    if not os.path.isfile(get_lock_path(path)):
        # Named from the project, since a stage may run from its wdir
        project_path = Path(
            os.path.relpath(
                os.path.realpath(path), calkit.core.find_project_dir()
            )
        ).as_posix()
        raise_error(
            f"{project_path} has no lock for its environment; run "
            f"'calkit check env -n {project_path}' or give an environment"
        )
    try:
        res = subprocess.run(sync_cmd, capture_output=not verbose, text=True)
        if res.returncode != 0:
            raise_error(
                f"Failed to set up {path}'s environment:\n"
                f"{(res.stderr or '').strip()}"
            )
        found = subprocess.run(
            find_cmd, capture_output=True, text=True, check=True
        )
    except FileNotFoundError:
        raise_error(f"uv is needed to run {path} in its own environment")
        raise
    except subprocess.CalledProcessError as e:
        raise_error(f"Can't find {path}'s Python: {e.stderr.strip()}")
        raise
    return found.stdout.strip()


@notebooks_app.command("execute-marimo")
def execute_marimo_notebook(
    path: Annotated[str, typer.Argument(help="Path to the marimo notebook.")],
    env_name: Annotated[
        str | None,
        typer.Option(
            "--environment",
            "-e",
            help=(
                "Environment to run the notebook in, which must include "
                "marimo; if not given, the one its '# /// script' block "
                "declares, locked beside it."
            ),
        ),
    ] = None,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check", help="Do not check environment before running."
        ),
    ] = False,
    cell_outputs: Annotated[
        list[str],
        typer.Option(
            "--output",
            "-o",
            help=(
                "Value, figure, or table the notebook defines to save, e.g., "
                "'kind=value,variable_name=k' or 'kind=figure,"
                "variable_name=fig,output_path=figures/fit.pdf'. Can be "
                "repeated."
            ),
        ),
    ] = [],
    html_path: Annotated[
        str | None,
        typer.Option(
            "--html",
            help=(
                "Also save the notebook as static HTML here, with marimo's "
                "'export html', which runs it again."
            ),
        ),
    ] = None,
    no_include_code: Annotated[
        bool,
        typer.Option(
            "--no-include-code", help="Leave the notebook's code out of HTML."
        ),
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
) -> None:
    """Run a marimo notebook, saving values, figures, and tables it defines,
    e.g., for a LaTeX document to cite, and optionally the notebook as HTML.
    """
    import shutil

    import calkit.tables
    from calkit.cli.main import run_in_env
    from calkit.models.pipeline import NotebookCellOutput

    # Check what's asked for before running anything
    if os.path.isabs(path):
        raise_error("Path must be relative")
    if not os.path.isfile(path):
        raise_error(f"Notebook does not exist: {path}")
    with open(path, encoding="utf-8") as f:
        head = f.read(calkit.notebooks.MARIMO_DETECT_N_BYTES)
    if not calkit.notebooks.is_marimo_notebook(head):
        raise_error(f"{path} is not a marimo notebook")
    try:
        outputs = [NotebookCellOutput.from_arg(a) for a in cell_outputs]
    except ValueError as e:
        raise_error(f"Invalid output: {e}")
    for o in outputs:
        if o.cell_id is not None or o.variable_name is None:
            raise_error(
                "Name each output of a marimo notebook by its variable alone"
            )
    if html_path is not None and not html_path.endswith(".html"):
        raise_error("HTML path must end with .html")
    # The notebook's own environment is set up first, so what's wrong with
    # it isn't reported as a failed run
    python_path = None
    if env_name is None:
        python_path = get_inline_python_path(path, verbose)
    # Outputs are saved into a scratch folder beside the values file, then
    # moved where they go, so a failed run leaves no values half-written
    values_path = calkit.notebooks.get_notebook_values_path(path)
    values_dir = os.path.dirname(values_path)
    values_dir_existed = os.path.isdir(values_dir)
    scratch_dir = os.path.join(values_dir, "_saving")
    if os.path.isdir(scratch_dir):
        shutil.rmtree(scratch_dir)
    os.makedirs(scratch_dir)
    runner_path = os.path.join(scratch_dir, "run.py")
    with open(runner_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(
            calkit.notebooks.get_marimo_runner_source(
                Path(path).as_posix(),
                outputs=[o.model_dump() for o in outputs],
                values_path=Path(scratch_dir, "values.json").as_posix(),
                tables_dir=Path(scratch_dir, "tables").as_posix(),
            )
        )
    # Each output is written again, so a stale one isn't kept, and one a
    # failed run wrote is removed
    out_paths = [o.output_path for o in outputs if o.output_path is not None]
    if html_path is not None:
        out_paths.append(html_path)
    for out_path in out_paths:
        if os.path.isfile(out_path):
            os.remove(out_path)
    date_env_vars = calkit.core.get_output_date_env_vars()
    succeeded = False
    try:
        try:
            # This machine's Python has no environment to run in
            if env_name == "_system":
                subprocess.run(
                    ["python", runner_path],
                    env=os.environ | date_env_vars,
                    check=True,
                )
            # The notebook's own, as uv runs it as a script, e.g., in
            # marimo's sandbox
            elif python_path is not None:
                subprocess.run(
                    [python_path, runner_path],
                    env=os.environ | date_env_vars,
                    check=True,
                )
            else:
                run_in_env(
                    ["python", Path(runner_path).as_posix()],
                    env_name=env_name,
                    env_var=[f"{k}={v}" for k, v in date_env_vars.items()],
                    no_check=no_check,
                    verbose=verbose,
                )
        except (typer.Exit, SystemExit, subprocess.CalledProcessError):
            raise_error(f"Failed to run {path}")
        saved = []
        if any(o.kind == "value" for o in outputs):
            os.makedirs(values_dir, exist_ok=True)
            shutil.move(os.path.join(scratch_dir, "values.json"), values_path)
            saved.append(values_path)
        for i, o in enumerate(outputs):
            if o.output_path is None:
                continue
            if o.kind == "table":
                with open(
                    os.path.join(scratch_dir, "tables", f"{i}.json"),
                    encoding="utf-8",
                ) as f:
                    table = json.load(f)
                calkit.tables.write_table(o.output_path, table, o.format)
            elif not os.path.isfile(o.output_path):
                raise_error(
                    f"{o.output_path} wasn't saved from '{o.variable_name}'"
                )
            saved.append(o.output_path)
        # marimo's static HTML comes from its own run of the notebook
        if html_path is not None:
            if os.path.dirname(html_path):
                os.makedirs(os.path.dirname(html_path), exist_ok=True)
            # marimo's flags are spelled out here rather than in the stage,
            # so a change to them doesn't make every stage stale
            args = ["export", "html", path, "--no-sandbox", "-f"]
            args += ["-o", html_path]
            if no_include_code:
                args.append("--no-include-code")
            # Exporting writes a session snapshot beside the notebook, which
            # is put back as it was
            session_path = os.path.join(
                os.path.dirname(path) or ".",
                "__marimo__",
                "session",
                os.path.basename(path) + ".json",
            )
            session_dirs = [
                d
                for d in (
                    os.path.dirname(os.path.dirname(session_path)),
                    os.path.dirname(session_path),
                )
                if not os.path.isdir(d)
            ]
            session_before = None
            if os.path.isfile(session_path):
                with open(session_path, "rb") as f:
                    session_before = f.read()
            try:
                if env_name not in (None, "_system"):
                    run_in_env(
                        ["marimo"] + args,
                        env_name=env_name,
                        env_var=[f"{k}={v}" for k, v in date_env_vars.items()],
                        no_check=True,
                        verbose=verbose,
                    )
                else:
                    # Resolved here, since a bare name doesn't find '.bat'
                    # or '.cmd' shims on Windows
                    marimo_cmd = [shutil.which("marimo") or "marimo"]
                    if python_path is not None:
                        marimo_cmd = [python_path, "-m", "marimo"]
                    subprocess.run(
                        marimo_cmd + args,
                        env=os.environ | date_env_vars,
                        check=True,
                    )
            except (
                typer.Exit,
                SystemExit,
                subprocess.CalledProcessError,
                FileNotFoundError,
            ):
                # marimo writes the HTML even when cells fail
                if os.path.isfile(html_path):
                    raise_error(f"Cells failed exporting {path} to HTML")
                raise_error(f"Failed to export {path}; is marimo installed?")
            finally:
                if session_before is not None:
                    with open(session_path, "wb") as f:
                        f.write(session_before)
                elif os.path.isfile(session_path):
                    os.remove(session_path)
                for d in reversed(session_dirs):
                    if os.path.isdir(d) and not os.listdir(d):
                        os.rmdir(d)
            if not os.path.isfile(html_path):
                raise_error(f"Export did not produce {html_path}")
            saved.append(html_path)
        if saved:
            typer.echo("Saved " + ", ".join(dict.fromkeys(saved)))
        succeeded = True
    finally:
        shutil.rmtree(scratch_dir, ignore_errors=True)
        if not succeeded:
            for out_path in out_paths:
                if os.path.isfile(out_path):
                    os.remove(out_path)
        if (
            not values_dir_existed
            and os.path.isdir(values_dir)
            and not os.listdir(values_dir)
        ):
            os.rmdir(values_dir)


@notebooks_app.command(
    name="export-marimo-wasm",
    help="Export a marimo notebook to a WebAssembly app.",
)
# This wraps `marimo export html-warm` rather than letting a stage call it
# through `calkit xenv` for two reasons.
#
# First, marimo's export is not self-contained. It requires the data an app
# reads to already sit in a `public` directory beside the notebook, and
# copies only that directory into the output. Nothing in marimo puts the
# files there, so without this step either the export ships an app whose
# data 404s, or the project keeps a generated `public` directory next to its
# source. We assemble a build directory instead, so nothing is generated in
# the project tree and the notebook's location doesn't matter.
#
# Second, a stage's command is recorded in dvc.lock, so it has to stay
# stable. Spelling out marimo's flags in the stage means every stage in
# every project goes stale when those flags change; keeping them here means
# one wrapper absorbs it.
def export_marimo_wasm(
    path: Annotated[str, typer.Argument(help="Notebook path.")],
    output_path: Annotated[
        str,
        typer.Option("-o", "--output", help="Output path for the app."),
    ],
    env_name: Annotated[
        str | None,
        typer.Option(
            "--environment",
            "-e",
            help=(
                "Name or path to the spec of the environment in which to "
                "export the notebook; must include marimo."
            ),
        ),
    ] = None,
    mode: Annotated[
        str,
        typer.Option(
            "--mode", help="Whether the app is read-only ('run') or editable."
        ),
    ] = "run",
    show_code: Annotated[
        bool,
        typer.Option("--show-code", help="Show notebook code in the app."),
    ] = False,
    layout_path: Annotated[
        str | None,
        typer.Option(
            "--layout",
            help=(
                "Path to the layout file named in the notebook's "
                "marimo.App(layout_file=...) call."
            ),
        ),
    ] = None,
    include_paths: Annotated[
        list[str],
        typer.Option(
            "--include",
            help=(
                "Path to publish with the app, copied beneath 'public' at "
                "its project-relative path. May be a glob, and may be "
                "repeated."
            ),
        ),
    ] = [],
    no_validate: Annotated[
        bool,
        typer.Option(
            "--no-validate",
            help=(
                "Skip executing the notebook to check it works before "
                "exporting."
            ),
        ),
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check", help="Do not check environment before exporting."
        ),
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
) -> None:
    import ast
    import glob
    import json
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    from calkit.cli.main import run_in_env
    from calkit.notebooks import MARIMO_DETECT_N_BYTES, is_marimo_notebook

    # The notebook kind is detected from the file rather than named in a
    # command per kind, so adding Jupyter export later is additive and
    # doesn't rename this one out from under anybody.
    if not os.path.isfile(path):
        raise_error(f"Notebook does not exist: {path}")
    with open(path) as f:
        head = f.read(MARIMO_DETECT_N_BYTES)
    # Named for the engine rather than for what it produces, so a future
    # export-jupyterlite sits beside it without either pretending to be a
    # generic 'export' whose options are actually engine-specific.
    if path.endswith(".ipynb") or not is_marimo_notebook(head):
        raise_error(
            f"{path} is not a marimo notebook; to render a Jupyter "
            "notebook to HTML use 'calkit nb execute --to html'"
        )
    if mode not in ("run", "edit"):
        raise_error(f"Invalid mode '{mode}'; use run or edit")
    # marimo copies the 'public' directory that sits next to the notebook, so
    # exporting in place would generate files in the project root. Assemble a
    # build directory instead, under .calkit/local, which carries its own
    # '*' .gitignore so this never needs an entry in the project's. Named for
    # the notebook's whole path, since two notebooks in different directories
    # can share a stem and would otherwise wipe out each other's build.
    build_name = Path(path).with_suffix("").as_posix().replace("/", "_")
    build_dir = (
        Path(calkit.ensure_local_dir()) / "marimo" / "build" / build_name
    )
    if build_dir.exists():
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True)
    build_notebook_path = build_dir / Path(path).name
    shutil.copy2(path, build_notebook_path)
    # marimo needs an inline PEP 723 block to know what to install in the
    # browser, and without one the app dies on its first third-party import.
    # Rather than make the notebook carry a second dependency spec beside the
    # project's environment, generate one into the build copy from what the
    # notebook actually imports. A hand-written block is left alone, so this
    # can still be overridden.
    source = build_notebook_path.read_text()
    if "# /// script" not in source:
        import_roots: set[str] = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                import_roots.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                # A relative import resolves within the project, not to a
                # distribution we could install
                if node.level == 0 and node.module:
                    import_roots.add(node.module.split(".")[0])
        import_roots -= sys.stdlib_module_names
        # Resolve module names to distribution names in the stage's own
        # environment, since they often differ (sklearn is scikit-learn) and
        # only that environment knows which distribution provided what.
        resolver = build_dir / "_resolve_dists.py"
        dists_path = build_dir / "_dists.json"
        resolver.write_text(
            "import json, sys\n"
            "from importlib.metadata import packages_distributions, version\n"
            "mods = json.loads(sys.argv[1])\n"
            "found = packages_distributions()\n"
            "out = {}\n"
            "for d in sorted({found.get(m, [m])[0] for m in mods}):\n"
            "    try:\n"
            "        out[d] = version(d)\n"
            "    except Exception:\n"
            "        out[d] = None\n"
            "open(sys.argv[2], 'w').write(json.dumps(out))\n"
        )
        run_in_env(
            [
                "python",
                str(resolver),
                json.dumps(sorted(import_roots)),
                str(dists_path),
            ],
            env_name=env_name,
            no_check=no_check,
            verbose=False,
            relaxed_check=True,
        )
        versions = json.loads(dists_path.read_text())
        resolver.unlink()
        dists_path.unlink()
        # Only packages micropip installs can meaningfully be pinned.
        # Anything Pyodide ships is a binary build whose version the runtime
        # fixes, so a pin there would record a version that never runs and
        # would actively conflict if pins were ever enforced. Ask marimo's
        # Pyodide lock which packages those are.
        provided = _pyodide_provided_packages()
        deps = ["marimo"]
        for dist, ver in sorted(versions.items()):
            if dist == "marimo":
                continue
            if ver is None or dist.lower().replace("_", "-") in provided:
                deps.append(dist)
            else:
                deps.append(f"{dist}=={ver}")
        block = (
            "# /// script\n"
            "# dependencies = [\n"
            + "".join(f'#     "{d}",\n' for d in deps)
            + "# ]\n# ///\n\n"
        )
        build_notebook_path.write_text(block + source)
        typer.echo(f"Declared dependencies for the browser: {', '.join(deps)}")
    # marimo resolves layout_file relative to the notebook, not the project,
    # so the copy has to keep that same relative position. These differ for
    # any notebook that doesn't sit at the project root.
    if layout_path is not None:
        if not os.path.isfile(layout_path):
            raise_error(f"Layout file does not exist: {layout_path}")
        notebook_dir = os.path.dirname(path)
        rel_layout = (
            os.path.relpath(layout_path, notebook_dir)
            if notebook_dir
            else layout_path
        )
        if rel_layout.startswith(".."):
            raise_error(
                f"Layout file {layout_path} is outside the notebook's "
                f"directory ({notebook_dir}); marimo can only reference a "
                "layout beneath it"
            )
        build_layout_path = build_dir / rel_layout
        build_layout_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(layout_path, build_layout_path)
    # Copy included paths beneath public/, preserving project-relative paths
    # so notebook code reads the same locally and in the browser
    public_dir = build_dir / "public"
    n_included = 0
    for pattern in include_paths:
        matches = sorted(glob.glob(pattern, recursive=True))
        if not matches:
            raise_error(f"No files match included path: {pattern}")
        for match in matches:
            dest = public_dir / match
            if os.path.isdir(match):
                shutil.copytree(match, dest, dirs_exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(match, dest)
            n_included += 1
    if include_paths:
        typer.echo(f"Copied {n_included} included path(s) into public")
    # We don't ship marimo, so it has to be in the project environment. Probe
    # for it up front, since otherwise a missing marimo surfaces as the
    # notebook failing to execute, which sends people looking in the wrong
    # place. run_in_env turns a failed command into raise_error, i.e., a
    # typer.Exit, rather than letting CalledProcessError out, so that's what
    # has to be caught to replace its message with a useful one.
    typer.echo("Checking marimo is available")
    try:
        run_in_env(
            ["marimo", "--version"],
            env_name=env_name,
            no_check=no_check,
            verbose=False,
            relaxed_check=True,
        )
    except (typer.Exit, subprocess.CalledProcessError, FileNotFoundError):
        raise_error(
            "marimo is not available in environment "
            f"'{env_name or 'default'}'; add it to that environment's "
            "dependencies. Calkit doesn't ship marimo."
        )
    # A WASM export never executes the notebook, and exits zero even if every
    # cell is broken, so without this a totally broken app ships green. An
    # 'html' export does execute, and fails properly. It only works after
    # assembly, since mo.notebook_location() then resolves to the build
    # directory, where public/ exists.
    if not no_validate:
        typer.echo("Checking the notebook executes")
        validate_path = build_dir / "_validate.html"
        try:
            run_in_env(
                ["marimo", "export", "html", str(build_notebook_path)]
                + ["-o", str(validate_path)],
                env_name=env_name,
                no_check=no_check,
                verbose=verbose,
                relaxed_check=True,
            )
        except (typer.Exit, subprocess.CalledProcessError):
            raise_error(
                "Notebook failed to execute; fix it or pass --no-validate. "
                "Note this runs in the project environment, not the "
                "browser's, so it can't catch every failure."
            )
        validate_path.unlink(missing_ok=True)
    cmd = ["marimo", "export", "html-wasm", str(build_notebook_path)]
    cmd += ["-o", output_path, "--mode", mode]
    if show_code:
        cmd.append("--show-code")
    typer.echo(f"Exporting {path} to {output_path}")
    run_in_env(
        cmd,
        env_name=env_name,
        no_check=no_check,
        verbose=verbose,
        relaxed_check=True,
    )
    if not Path(output_path).exists():
        raise_error(f"Export did not produce {output_path}")
    typer.echo(f"Exported app to {output_path}")

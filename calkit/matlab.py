"""Functionality for working with MATLAB."""

import datetime
import glob
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

MPM_DOCS_URL = "https://www.mathworks.com/help/install/ug/mpminstall.html"
# MathWorks' list of each release's products, as mpm names them
PRODUCT_LIST_URL = (
    "https://raw.githubusercontent.com/mathworks-ref-arch/matlab-dockerfile/"
    "main/mpm-input-files/{release}/mpm-input-{release_lower}.txt"
)

DOCKERFILE_TEMPLATE = r"""
# Copyright 2023-2025 The MathWorks, Inc.

# To specify which MATLAB release to install in the container, edit the value of the MATLAB_RELEASE argument.
# Use uppercase to specify the release, for example: ARG MATLAB_RELEASE=R2021b
ARG MATLAB_RELEASE={matlab_version}

# Specify the extra products to install into the image. These products can either be toolboxes or support packages.
# This is a space delimited list with each product having underscores and capitalized names
ARG ADDITIONAL_PRODUCTS="{additional_products}"

# This Dockerfile builds on the Ubuntu-based mathworks/matlab image.
# To check the available matlab images, see: https://hub.docker.com/r/mathworks/matlab
FROM mathworks/matlab:$MATLAB_RELEASE

# Declare the global argument to use at the current build stage
ARG MATLAB_RELEASE
ARG ADDITIONAL_PRODUCTS

# By default, the MATLAB container runs as user "matlab". To install mpm dependencies, switch to root.
USER root

# Install mpm dependencies
RUN export DEBIAN_FRONTEND=noninteractive \
    && apt-get update \
    && apt-get install --no-install-recommends --yes \
        wget \
        ca-certificates \
    && apt-get clean \
    && apt-get autoremove \
    && rm -rf /var/lib/apt/lists/*

# Run mpm to install MathWorks products into the existing MATLAB installation directory,
# and delete the mpm installation afterwards.
# Modify it by setting the ADDITIONAL_PRODUCTS defined above,
# e.g., ADDITIONAL_PRODUCTS="Statistics_and_Machine_Learning_Toolbox Parallel_Computing_Toolbox MATLAB_Coder".
# If mpm fails to install successfully then output the logfile to the terminal, otherwise cleanup.

# Switch to user matlab, and pass in $HOME variable to mpm,
# so that mpm can set the correct root folder for the support packages.
{additional_products_block}

# When running the container a license file can be mounted,
# or a license server can be provided as an environment variable.
# For more information, see https://hub.docker.com/r/mathworks/matlab

# Alternatively, you can provide a license server to use
# with the docker image while building the image.
# Specify the host and port of the machine that serves the network licenses
# if you want to bind in the license info as an environment variable.
# You can also build with something like --build-arg LICENSE_SERVER=27000@MyServerName,
# in which case you should uncomment the following two lines.
# If these lines are uncommented, $LICENSE_SERVER must be a valid license
# server or browser mode will not start successfully.
# ARG LICENSE_SERVER
# ENV MLM_LICENSE_FILE=$LICENSE_SERVER

# The following environment variables allow MathWorks to understand how this MathWorks
# product is being used. This information helps us make MATLAB even better.
# Your content, and information about the content within your files, is not shared with MathWorks.
# To opt out of this service, delete the environment variables defined in the following line.
# See the Help Make MATLAB Even Better section in the accompanying README to learn more:
# https://github.com/mathworks-ref-arch/matlab-dockerfile#help-make-matlab-even-better
ENV MW_DDUX_FORCE_ENABLE=true MW_CONTEXT_TAGS=$MW_CONTEXT_TAGS,MATLAB:TOOLBOXES:DOCKERFILE:V1

WORKDIR /home/matlab
# Inherit ENTRYPOINT and CMD from base image.
""".strip()

ADDITIONAL_PRODUCTS_BLOCK = r"""
WORKDIR /tmp
USER matlab
RUN wget -q https://www.mathworks.com/mpm/glnxa64/mpm \
    && chmod +x mpm \
    && EXISTING_MATLAB_LOCATION=$(dirname $(dirname $(readlink -f $(which matlab)))) \
    && sudo HOME=${HOME} ./mpm install \
        --destination=${EXISTING_MATLAB_LOCATION} \
        --release=${MATLAB_RELEASE} \
        --products ${ADDITIONAL_PRODUCTS} \
    || (echo "MPM Installation Failure. See below for more information:" && cat /tmp/mathworks_root.log && false) \
    && sudo rm -rf mpm /tmp/mathworks_root.log
"""


def create_dockerfile(
    matlab_version: Literal["R2023a", "R2023b", "R2024a", "R2024b", "R2025a"],
    additional_products: list[
        Literal["Simulink", "5G_Toolbox", "Simscape"]
    ] = [],
    write: bool = True,
    fpath_out: str = "Dockerfile",
) -> str:
    additional_products_txt = " ".join(additional_products)
    if additional_products:
        additional_products_block = ADDITIONAL_PRODUCTS_BLOCK
    else:
        additional_products_block = ""
    dockerfile_txt = DOCKERFILE_TEMPLATE.format(
        matlab_version=matlab_version,
        additional_products=additional_products_txt,
        additional_products_block=additional_products_block,
    )
    if write:
        with open(fpath_out, "w") as f:
            f.write(dockerfile_txt)
    return dockerfile_txt


def get_docker_image_name(ck_info: dict, env_name: str) -> str:
    env = ck_info["environments"][env_name]
    products = env.get("products", [])
    version = env.get("version")
    # Compute MD5 hash of products list to create a unique image tag
    products_md5 = hashlib.md5(
        " ".join(sorted(products)).encode("utf-8")
    ).hexdigest()[:8]
    return f"matlab:{version.lower()}-{products_md5}"


def get_docker_run_cmd(
    image_name: str,
    args: list[str],
    wdir: str | None = None,
    matlab_path: list[str] | None = None,
) -> list[str]:
    """Return the command that runs MATLAB's command line in its Docker
    image, with this directory, the project's, mounted at ``/work`` and
    MATLAB started in ``wdir`` inside it, and project folders, relative to
    it, on the path.
    """
    import calkit.core

    license_server = os.getenv("MATLAB_LICENSE_SERVER")
    if license_server is None:
        raise ValueError(
            "MATLAB_LICENSE_SERVER environment variable must be set"
        )
    matlab_wdir = Path("/work", wdir or ".").as_posix()
    cmd = [
        "docker",
        "run",
        "--platform",
        "linux/amd64",  # Ensure compatibility with MATLAB
        # A pipeline stage is nobody's terminal session: asking for a
        # TTY there puts the user's terminal into raw mode for the
        # duration, and the container's own line discipline stops
        # translating newlines, so everything the stage prints
        # staircases down the screen. DVC sets DVC_STAGE for the
        # commands it runs, which is how a stage is told apart from
        # someone running 'calkit xenv' themselves
        "-it" if calkit.core.is_tty() and not os.getenv("DVC_STAGE") else "-i",
        "--rm",
        "-w",
        matlab_wdir,
        "-v",
        f"{os.getcwd()}:/work",
        "-e",
        f"MLM_LICENSE_FILE={license_server}",
    ]
    if matlab_path:
        cmd += [
            "-e",
            "MATLABPATH="
            + ":".join(Path("/work", p).as_posix() for p in matlab_path),
        ]
    return cmd + [image_name, "-sd", matlab_wdir] + args


def _is_valid_project_path(path: str) -> bool:
    """Check if a path is valid for the project (no traversal,
    not absolute, not URL).
    """
    # Use the same validation as in calkit.detect to ensure consistency
    if not path or not path.strip():
        return False
    # Reject any URI-like scheme (http, https, ftp, s3, gs, etc.)
    if path.startswith(("http://", "https://", "ftp://", "s3://", "gs://")):
        return False
    # Reject absolute filesystem paths
    if os.path.isabs(path):
        return False
    # Reject special system paths
    if path.startswith(("/dev/", "/proc/", "/sys/", "~")):
        return False
    # Reject any path traversal via ..
    if ".." in path:
        return False
    return True


def _extract_matlab_string_assignments(code: str) -> dict[str, str]:
    """Extract simple string variable assignments from MATLAB code.

    Returns a dict mapping variable names to their string values.
    Only tracks direct assignments like: var = 'path/to/file'
    or var = fullfile('dir', 'file')
    """
    assignments = {}
    # Pattern for simple string assignments
    # Matches: varname = 'string' or varname = "string"
    pattern = re.compile(
        r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*['\"](.*?)['\"]",
        flags=re.MULTILINE,
    )
    for name, value in pattern.findall(code):
        assignments[name] = value
    # Also extract fullfile() assignments
    # Matches: varname = fullfile(...)
    fullfile_pattern = re.compile(
        r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(fullfile\s*\([^)]+\))",
        flags=re.MULTILINE,
    )
    for name, fullfile_expr in fullfile_pattern.findall(code):
        resolved = _resolve_fullfile_expr(fullfile_expr, assignments)
        if resolved:
            assignments[name] = resolved
    return assignments


def _resolve_fullfile_expr(expr: str, variables: dict[str, str]) -> str | None:
    """Resolve a fullfile() expression to a path string.

    Handles: fullfile('dir', 'subdir', 'file.txt')
    or: fullfile(var, 'file.txt')

    Parameters
    ----------
    expr : str
        The fullfile expression (e.g., "fullfile('data', 'raw.csv')")
    variables : dict[str, str]
        Dictionary of known variable assignments

    Returns
    -------
    str | None
        Resolved path or None if unable to resolve
    """
    # Extract arguments from fullfile(...)
    match = re.match(r"fullfile\s*\((.*)\)", expr.strip())
    if not match:
        return None
    args_str = match.group(1)
    # Split by comma, but need to be careful with nested calls
    # Simple approach: split by comma and handle string literals
    parts = []
    current = ""
    in_string = False
    string_char = None
    paren_depth = 0
    for char in args_str:
        if char in ["'", '"'] and not in_string:
            in_string = True
            string_char = char
        elif char == string_char and in_string:
            in_string = False
            string_char = None
        elif char == "(" and not in_string:
            paren_depth += 1
        elif char == ")" and not in_string:
            paren_depth -= 1
        elif char == "," and not in_string and paren_depth == 0:
            parts.append(current.strip())
            current = ""
            continue
        current += char
    if current.strip():
        parts.append(current.strip())
    # Resolve each part
    resolved_parts = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        # String literal
        if (part[0] in ["'", '"']) and (part[-1] == part[0]):
            resolved_parts.append(part[1:-1])
        # Variable reference
        elif part in variables:
            resolved_parts.append(variables[part])
        else:
            # Can't resolve this part, give up
            return None
    if not resolved_parts:
        return None
    # Join with os.path.join
    return os.path.join(*resolved_parts)


def _resolve_matlab_path_expr(
    expr: str, variables: dict[str, str]
) -> str | None:
    """Resolve a MATLAB path expression from a regex match.

    Handles:
    - Literal strings: 'file.csv' or "file.csv"
    - Variable references: raw_path
    - fullfile() expressions: fullfile('data', 'file.csv')
    """
    expr = expr.strip()
    if not expr:
        return None
    # fullfile() expression
    if expr.startswith("fullfile"):
        return _resolve_fullfile_expr(expr, variables)
    # Literal string
    if (expr[0] in ["'", '"']) and (expr[-1] == expr[0]):
        return expr[1:-1]
    # Variable reference
    if expr in variables:
        return variables[expr]
    return None


def _detect_matlab_io_static(
    content: str, script_dir: str = ".", wdir: str = "."
) -> dict[str, list[str]]:
    """Detect inputs and outputs from MATLAB code using static analysis.

    Parameters
    ----------
    content : str
        MATLAB code content to analyze
    script_dir : str
        Directory containing the script (for resolving relative paths)
    wdir : str
        Working directory from which the script will be executed

    Returns
    -------
    dict
        Dictionary with 'inputs' and 'outputs' keys containing detected paths
    """
    inputs = []
    outputs = []
    # Remove block comments (%{ ... %}) first, before removing line comments
    content = re.sub(r"%\{.*?%\}", "", content, flags=re.DOTALL)
    # Then remove MATLAB line comments (% to end of line)
    content = re.sub(r"%.*$", "", content, flags=re.MULTILINE)
    # Extract variable assignments for path tracking
    matlab_vars = _extract_matlab_string_assignments(content)
    # Detect function/script calls (potential dependencies)
    # Look for calls like: functionName(...) or run('script.m')
    run_pattern = r"run\s*\(\s*['\"]([^'\"]+\.m)['\"]\s*\)"
    run_matches = re.findall(run_pattern, content)
    for match in run_matches:
        if not os.path.isabs(match):
            full_path = os.path.join(script_dir, match)
            if os.path.exists(full_path):
                rel_path = os.path.relpath(full_path)
                # Convert to POSIX format for cross-platform compatibility
                inputs.append(Path(rel_path).as_posix())
            elif _is_valid_project_path(match):
                inputs.append(match)
    # Detect input file operations - now supporting variables and fullfile()
    # These patterns capture literals, variables, or fullfile() expressions
    read_patterns = [
        r"load\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"readtable\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"readmatrix\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"readcell\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"csvread\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"xlsread\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"fopen\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*,\s*['\"]r",
        r"imread\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"audioread\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"VideoReader\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"parquetread\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"h5read\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*,",
    ]
    # Process read patterns with variable resolution
    for pattern in read_patterns:
        matches = re.findall(pattern, content)
        for match in matches:
            resolved = _resolve_matlab_path_expr(match, matlab_vars)
            if resolved:
                inputs.append(resolved)
    # Detect output file operations, supporting variables and fullfile()
    write_patterns = [
        r"save\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"writetable\s*\(\s*[^,]+,\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"writematrix\s*\(\s*[^,]+,\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"writecell\s*\(\s*[^,]+,\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"csvwrite\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*,",
        r"xlswrite\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*,",
        r"fopen\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*,\s*['\"]w",
        r"imwrite\s*\(\s*[^,]+,\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"audiowrite\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*,",
        r"VideoWriter\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"parquetwrite\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*,",
        r"parquetwrite\s*\(\s*[^,]+,\s*(['\"]([^'\"]+)['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"h5write\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*,",
        r"h5create\s*\(\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*,",
    ]
    # Graphics output patterns, supporting variables and fullfile()
    graphics_patterns = [
        r"saveas\s*\([^,]+,\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"print\s*\([^,]*,\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"exportgraphics\s*\([^,]+,\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
        r"savefig\s*\([^,]*,\s*(['\"][^'\"]+['\"]|fullfile\s*\([^)]+\)|[A-Za-z_][A-Za-z0-9_]*)\s*[,)]",
    ]
    # Process write and graphics patterns with variable resolution
    for pattern in write_patterns + graphics_patterns:
        matches = re.findall(pattern, content)
        for match in matches:
            # Handle tuple matches from nested groups
            if isinstance(match, tuple):
                match = (
                    match[0]
                    if match[0]
                    else (match[1] if len(match) > 1 else "")
                )
            resolved = _resolve_matlab_path_expr(match, matlab_vars)
            if resolved:
                outputs.append(resolved)
    # Filter out invalid paths and normalize relative paths
    cwd = os.path.abspath(wdir)

    def normalize_project_path(path: str) -> str | None:
        if not path or not path.strip():
            return None
        if path.startswith(
            ("http://", "https://", "ftp://", "s3://", "gs://")
        ):
            return None
        if os.path.isabs(path) or path.startswith(
            ("/dev/", "/proc/", "/sys/", "~")
        ):
            return None
        # MATLAB paths are relative to the script directory, not wdir
        # (since that's where MATLAB interprets relative paths from)
        normalized = os.path.normpath(os.path.join(script_dir, path))
        normalized_abs = os.path.abspath(normalized)
        try:
            common = os.path.commonpath([cwd, normalized_abs])
        except ValueError:
            return None
        if common != cwd:
            return None
        try:
            normalized_rel = os.path.relpath(normalized_abs, cwd)
        except ValueError:
            normalized_rel = normalized
        return Path(normalized_rel).as_posix()

    normalized_inputs = []
    for p in inputs:
        normalized = normalize_project_path(p)
        if normalized is not None:
            normalized_inputs.append(normalized)
    normalized_outputs = []
    for p in outputs:
        normalized = normalize_project_path(p)
        if normalized is not None:
            normalized_outputs.append(normalized)
    # Remove duplicates while preserving order
    inputs = list(dict.fromkeys(normalized_inputs))
    outputs = list(dict.fromkeys(normalized_outputs))
    return {"inputs": inputs, "outputs": outputs}


def get_deps_from_matlab(
    filepath: str,
    environment: str = "_system",
    matlab_path: list[str] | None = None,
    env_add_path: str = "merge",
    fallback: bool = True,
) -> list[str]:
    """Automatically get dependencies from MATLAB.

    Uses MATLAB's requiredFilesAndProducts to discover dependencies.
    If MATLAB cannot be invoked or returns an error, falls back to
    static analysis, or with ``fallback`` off, raises ``RuntimeError``.

    Parameters
    ----------
    filepath : str
        Path to the MATLAB file (.m) to analyze
    environment : str
        Environment name to use for running MATLAB. Default is "_system".
    matlab_path : list[str] | None
        The stage's folders on the path, relative to here.
    env_add_path : str
        How the stage combines them with its environment's.

    Returns
    -------
    list[str]
        List of dependency file paths in POSIX format.
    """
    return get_deps_from_matlab_files(
        [filepath], environment, matlab_path, env_add_path, fallback=fallback
    )[filepath]


def get_deps_from_matlab_files(
    filepaths: list[str],
    environment: str = "_system",
    matlab_path: list[str] | None = None,
    env_add_path: str = "merge",
    fallback: bool = True,
) -> dict[str, list[str]]:
    """Get the dependencies of each of several MATLAB files, by path, with
    MATLAB started once.

    Falls back to static analysis if MATLAB can't be run, which finds far
    fewer, or with ``fallback`` off, raises ``RuntimeError`` saying why.
    """
    import calkit

    def get_static() -> dict[str, list[str]]:
        return {f: _get_deps_from_matlab_static(f) for f in filepaths}

    kind = None
    if environment != "_system":
        # Found from a stage's folder too, which its paths are relative to
        envs = (
            calkit.load_calkit_info(wdir=calkit.find_project_dir()).get(
                "environments"
            )
            or {}
        )
        kind = (envs.get(environment) or {}).get("kind")
        # What a switch picks here, which is what the stage runs in
        if kind == calkit.environments.SWITCH_KIND:
            try:
                picked = calkit.environments.resolve_switch(environment, envs)
            except ValueError:
                picked = None
            picked_env = (
                calkit.environments.get_env(picked, envs) if picked else None
            )
            kind = (picked_env or {}).get("kind")
    # Octave has no requiredFilesAndProducts
    if kind == "octave" or not filepaths:
        return get_static()
    # Run as the stage is, in its MATLAB environment with its folders, or
    # started here, since a startup file or MATLAB's default folder could
    # otherwise put it elsewhere. Another kind of environment starts it in
    # the project where that is, e.g., in a container. A list avoids shell
    # injection.
    if environment == "_system":
        cmd_list = ["matlab", "-sd", os.getcwd(), "-batch"]
    elif kind not in ("matlab", "matlab-docker"):
        cmd_list = ["calkit", "xenv", "-n", environment, "--no-check", "--"]
        cmd_list += ["matlab", "-batch"]
    else:
        cmd_list = ["calkit", "matlab", "-e", environment]
        if kind == "matlab-docker":
            cmd_list.append("--no-env-check")
        for path in matlab_path or []:
            cmd_list += ["-p", path]
        if env_add_path != "merge":
            cmd_list += ["--env-add-path", env_add_path]
        cmd_list.append("-c")
    # A MATLAB environment's own folders are what the stage runs with, but
    # otherwise any of the project's might be added by the code itself
    matlab_code = "" if kind == "matlab" else "addpath(genpath(pwd)); "
    # Each file's are printed after a line marking it. It's only found by a
    # relative path if its folder is on MATLAB's path, so it's made absolute
    # from MATLAB's folder, which in Docker isn't this one, and what it
    # needs is said relative to it.
    marker = "::calkit-deps-of::"
    for n, filepath in enumerate(filepaths):
        quoted = os.path.relpath(filepath).replace("'", "''")
        find = (
            "f = matlab.codetools.requiredFilesAndProducts("
            f"fullfile(pwd, '{quoted}')); "
        )
        # By its full path, a class folder's method is taken for the whole
        # class, and what its other methods need, so it's found on the path
        # first
        if "@" in Path(quoted).parent.as_posix():
            find = (
                "try; f = matlab.codetools.requiredFilesAndProducts("
                f"'{quoted}'); catch; {find}end; "
            )
        matlab_code += (
            f"disp('{marker}{n}'); "
            + find
            + "for i=1:numel(f); disp(strrep(f{i}, [pwd filesep], '')); end; "
        )
    cmd_list.append(matlab_code)
    try:
        result = subprocess.run(
            cmd_list,
            capture_output=True,
            text=True,
            timeout=60 + 60 * len(filepaths),
        )
    except (subprocess.TimeoutExpired, Exception) as e:
        if not fallback:
            raise RuntimeError(f"Failed to run MATLAB: {e}")
        return get_static()
    if result.returncode != 0 or marker not in result.stdout:
        if not fallback:
            output = (result.stderr.strip() or result.stdout.strip())[-2000:]
            raise RuntimeError(f"Failed to run MATLAB: {output}")
        return get_static()
    found: dict[str, list[str]] = {}
    answered = set()
    current = None
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith(marker):
            current = filepaths[int(line.removeprefix(marker))]
            found[current] = []
            continue
        # MATLAB can print other things too, e.g., a warning
        if current is None or not os.path.isfile(line):
            continue
        try:
            # Relative to here, in POSIX form for DVC
            rel_posix = Path(os.path.relpath(line)).as_posix()
        except Exception:
            continue
        answered.add(current)
        # Not the file itself
        if (
            rel_posix not in found[current]
            and rel_posix != Path(current).as_posix()
        ):
            found[current].append(rel_posix)
    # It names the file itself, so one with no files wasn't answered, and
    # falls back too
    for filepath in filepaths:
        if filepath not in answered:
            if not fallback:
                raise RuntimeError(f"MATLAB listed no files for '{filepath}'")
            found[filepath] = _get_deps_from_matlab_static(filepath)
    return found


def _get_deps_from_matlab_static(filepath: str) -> list[str]:
    """Get dependencies using static analysis as fallback.

    Parameters
    ----------
    filepath : str
        Path to the MATLAB file to analyze

    Returns
    -------
    list[str]
        List of dependency file paths
    """
    if not os.path.exists(filepath):
        return []
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            content = f.read()
    except (UnicodeDecodeError, IOError):
        return []
    script_dir = os.path.dirname(filepath) if filepath else "."
    # For static fallback, assume script is run from current directory
    io_info = _detect_matlab_io_static(content, script_dir, wdir=".")
    # Dependencies are the inputs detected by static analysis
    return io_info["inputs"].copy()


def detect_matlab_script_io(
    script_path: str,
    environment: str = "_system",
    wdir: str | None = None,
    matlab_path: list[str] | None = None,
    env_add_path: str = "merge",
    matlab_deps: list[str] | None = None,
    fallback: bool = True,
) -> dict[str, list[str]]:
    """Detect inputs and outputs for a MATLAB script.

    ``matlab_deps`` are what MATLAB found it needs, if already known, e.g.,
    from ``get_deps_from_matlab_files``.

    Tries to use MATLAB's requiredFilesAndProducts to detect script
    dependencies. Falls back to static analysis if MATLAB is
    unavailable or fails.

    Parameters
    ----------
    script_path : str
        Path to the MATLAB script (.m file)
    environment : str
        Environment name to use for running MATLAB. Default is "_system".
    wdir : str | None
        Working directory from which the script will be executed.

    Returns
    -------
    dict
        Dictionary with 'inputs' and 'outputs' keys containing detected file paths.
    """
    # Get .m file dependencies from MATLAB's requiredFilesAndProducts
    if matlab_deps is None:
        matlab_deps = get_deps_from_matlab(
            script_path,
            environment,
            matlab_path,
            env_add_path,
            fallback=fallback,
        )
    # Also use static analysis to detect data file I/O
    # (requiredFilesAndProducts only detects .m files, not data files)
    if not os.path.exists(script_path):
        static_inputs = []
        outputs = []
    else:
        try:
            with open(script_path, "r", encoding="utf-8") as f:
                content = f.read()
            script_dir = os.path.dirname(script_path) if script_path else "."
            effective_wdir = wdir or "."
            io_info = _detect_matlab_io_static(
                content, script_dir, wdir=effective_wdir
            )
            static_inputs = io_info["inputs"]
            outputs = io_info["outputs"]
        except (UnicodeDecodeError, IOError):
            static_inputs = []
            outputs = []
    # Combine MATLAB dependencies with static inputs and remove duplicates
    all_inputs = matlab_deps + static_inputs
    inputs = list(
        dict.fromkeys(all_inputs)
    )  # Remove duplicates, preserve order
    return {"inputs": inputs, "outputs": outputs}


def detect_matlab_command_io(
    command: str,
    environment: str = "_system",
    wdir: str | None = None,
    matlab_path: list[str] | None = None,
    env_add_path: str = "merge",
    fallback: bool = True,
) -> dict[str, list[str]]:
    """Detect inputs and outputs for a MATLAB command.

    Tries to use MATLAB's requiredFilesAndProducts by creating a
    temporary file. Falls back to static analysis if MATLAB is
    unavailable or fails, or with ``fallback`` off, raises
    ``RuntimeError``.

    Parameters
    ----------
    command : str
        MATLAB command code to analyze
    environment : str
        Environment name to use for running MATLAB. Default is "_system".
    wdir : str, optional
        Working directory to create the temporary file in. Defaults to
        current directory.

    Returns
    -------
    dict
        Dictionary with 'inputs' and 'outputs' keys containing detected file paths.
    """
    if wdir is None:
        wdir = "."
    # Try MATLAB detection first by creating a temporary file
    temp_path = None
    try:
        # Create a temporary .m file to analyze dependencies
        with tempfile.NamedTemporaryFile(
            mode="w+t", suffix=".m", dir=wdir, delete=False
        ) as f:
            f.write(command)
            temp_path = f.name
        matlab_deps = get_deps_from_matlab(
            temp_path,
            environment,
            matlab_path,
            env_add_path,
            fallback=fallback,
        )
        # Normalize dependency paths and remove the temporary file entry
        root_dir = os.path.realpath(wdir)
        temp_real = os.path.realpath(temp_path)
        temp_norm = Path(temp_real).as_posix()
        normalized_deps: list[str] = []
        for dep in matlab_deps:
            if not dep:
                continue
            # Resolve relative and absolute paths
            if os.path.isabs(dep):
                dep_full = os.path.realpath(dep)
            else:
                dep_full = os.path.realpath(os.path.join(root_dir, dep))
            # Filter out dependencies outside the working directory
            try:
                common = os.path.commonpath([root_dir, dep_full])
            except ValueError:
                # Different drives or invalid paths; treat as out-of-project
                continue
            if common != root_dir:
                continue
            dep_norm = Path(dep_full).as_posix()
            # Exclude the temporary file itself
            if dep_norm != temp_norm:
                # Convert to relative path from working directory
                dep_rel = os.path.relpath(dep_full, root_dir)
                normalized_deps.append(Path(dep_rel).as_posix())
        matlab_deps = normalized_deps
        # Use static analysis to detect data file I/O
        io_info = _detect_matlab_io_static(command, wdir, wdir=wdir)
        static_inputs = io_info["inputs"]
        outputs = io_info["outputs"]
        # Combine MATLAB dependencies with static inputs
        all_inputs = matlab_deps + static_inputs
        deps = list(dict.fromkeys(all_inputs))  # Remove duplicates
        return {"inputs": deps, "outputs": outputs}
    finally:
        # Clean up the temporary file
        if temp_path:
            try:
                os.unlink(temp_path)
            except FileNotFoundError:
                # File may have already been removed; ignore in cleanup
                pass


def get_store_dir() -> str:
    """Return the directory MATLAB releases and ``mpm`` are kept in."""
    import calkit

    home = os.path.abspath(calkit.get_user_home())
    return os.path.join(home, ".calkit", "matlab")


def normalize_release(release: str) -> str:
    """Write a MATLAB release as MathWorks does, e.g., ``R2025b``."""
    release = str(release).strip()
    if not re.fullmatch(r"[Rr]\d{4}[ABab]", release):
        raise ValueError(
            f"'{release}' isn't a MATLAB release, which looks like 'R2025b'"
        )
    return "R" + release[1:5] + release[5].lower()


def parse_release_spec(spec: str | list[str]) -> list[list[tuple[str, str]]]:
    """Read which MATLAB releases a spec allows, as alternatives, each a
    list of conditions that all hold, e.g., ``[[(">=", "R2023b"), ("<",
    "R2026a")]]``.

    A spec is a release, conditions joined by commas, e.g.,
    ``>=R2023b,<R2026a``, or a list of these, any of which will do.
    """
    items = spec if isinstance(spec, list) else [spec]
    if not items:
        raise ValueError("A MATLAB release spec can't be an empty list")
    alternatives = []
    for item in items:
        conditions = []
        for part in str(item).split(","):
            found = re.fullmatch(r"\s*(>=|<=|==|!=|>|<)?\s*(\S+)\s*", part)
            try:
                if found is None:
                    raise ValueError()
                release = normalize_release(found[2])
            except ValueError:
                raise ValueError(
                    f"'{item}' isn't a MATLAB release spec, e.g., 'R2025b' "
                    "or '>=R2023b,<R2026a'"
                ) from None
            conditions.append((found[1] or "==", release))
        alternatives.append(conditions)
    return alternatives


def normalize_release_spec(spec: str | list[str]) -> str | list[str]:
    """Write a MATLAB release spec with releases as MathWorks writes them,
    checking it, e.g., ``>=R2023b,<R2026a``.
    """
    written = [
        ",".join(("" if op == "==" else op) + r for op, r in conditions)
        for conditions in parse_release_spec(spec)
    ]
    return written if isinstance(spec, list) else written[0]


def format_release_spec(spec: str | list[str]) -> str:
    """Write a MATLAB release spec for a message, e.g., ``R2024b or
    >=R2025b``.
    """
    written = normalize_release_spec(spec)
    return " or ".join(written) if isinstance(written, list) else written


def release_matches(release: str, spec: str | list[str]) -> bool:
    """Whether a MATLAB release is one a spec allows."""
    import operator

    ops = {
        ">=": operator.ge,
        "<=": operator.le,
        "==": operator.eq,
        "!=": operator.ne,
        ">": operator.gt,
        "<": operator.lt,
    }
    # Written as MathWorks does, releases sort as text
    release = normalize_release(release)
    return any(
        all(ops[op](release, other) for op, other in conditions)
        for conditions in parse_release_spec(spec)
    )


def get_exact_release(spec: str | list[str]) -> str | None:
    """Return the release a spec allows if it allows only one."""
    alternatives = parse_release_spec(spec)
    if len(alternatives) == 1 and len(alternatives[0]) == 1:
        op, release = alternatives[0][0]
        if op == "==":
            return release
    return None


def select_release(
    spec: str | list[str], releases: Iterable[str]
) -> str | None:
    """Return the newest of some MATLAB releases a spec allows, if any."""
    allowed = [r for r in releases if release_matches(r, spec)]
    return max(allowed, key=normalize_release) if allowed else None


def get_known_releases(today: datetime.date | None = None) -> list[str]:
    """Return the MATLAB releases ``mpm`` can install, newest first,
    taking an 'a' release to be out by June and a 'b' by October, since
    they've shipped as late as May and September.
    """
    today = today or datetime.date.today()
    releases = []
    for year in range(today.year, 2016, -1):
        for half, month in (("b", 10), ("a", 6)):
            if (year, month) <= (today.year, today.month):
                releases.append(f"R{year}{half}")
    return [r for r in releases if r >= "R2017b"]


def normalize_products(products: list[str] | None) -> list[str]:
    """Write MATLAB products as ``mpm`` takes them, e.g.,
    ``Optimization_Toolbox``, sorted and without MATLAB itself.
    """
    names = {re.sub(r"[\s_]+", "_", str(p).strip()) for p in products or []}
    return sorted(n for n in names if n and n.lower() != "matlab")


def get_product_names(release: str) -> set[str] | None:
    """Return the products a release has, as ``mpm`` names them, from
    MathWorks' list, kept once downloaded, or None if it can't be had,
    e.g., offline.
    """
    import requests

    fpath = os.path.join(get_store_dir(), "products", f"{release}.txt")
    if not os.path.isfile(fpath):
        url = PRODUCT_LIST_URL.format(
            release=release, release_lower=release.lower()
        )
        try:
            resp = requests.get(url, timeout=30)
            resp.raise_for_status()
        except requests.RequestException:
            return None
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(resp.text)
    with open(fpath, encoding="utf-8") as f:
        names = set(re.findall(r"(?m)^#?product\.(\S+)", f.read()))
    return names or None


def check_products(products: list[str], release: str | None) -> list[str]:
    """Return products as a release names them, in any case, raising if
    one isn't a product of it.

    Not checked if the release or its products aren't known, e.g., offline.
    """
    import difflib

    names = get_product_names(release) if release and products else None
    if not names:
        return products
    by_lower = {n.lower(): n for n in names}
    checked = []
    for product in products:
        name = by_lower.get(product.lower())
        if name is None:
            message = (
                f"'{product.replace('_', ' ')}' isn't a MATLAB {release} "
                "product"
            )
            close = difflib.get_close_matches(product, names, n=1)
            if close:
                message += f"; did you mean '{close[0].replace('_', ' ')}'?"
            raise ValueError(message)
        checked.append(name)
    return sorted(set(checked))


def read_version_info(root: str) -> dict[str, str]:
    """Read a MATLAB installation's version info, without starting it."""
    try:
        with open(
            os.path.join(root, "VersionInfo.xml"), encoding="utf-8"
        ) as f:
            text = f.read()
    except OSError:
        return {}
    return {
        key: found[1].strip()
        for key in ("version", "release", "description")
        if (found := re.search(rf"<{key}>([^<]*)</{key}>", text))
    }


def get_release(root: str) -> str | None:
    """Read which release a MATLAB installation is, without starting it."""
    release = read_version_info(root).get("release") or ""
    return release if re.fullmatch(r"R\d{4}[ab]", release) else None


def get_version(root: str) -> str | None:
    """Read a MATLAB installation's version as its ``version`` function
    gives it, e.g., ``25.2.0.3177638 (R2025b) Update 5``, without starting
    it.
    """
    info = read_version_info(root)
    if not info.get("version"):
        return None
    version = info["version"]
    if info.get("release"):
        version += f" ({info['release']})"
    if info.get("description"):
        version += f" {info['description']}"
    return version


def get_exe_path(root: str) -> str:
    """Return the path of a MATLAB installation's executable."""
    name = "matlab.exe" if sys.platform == "win32" else "matlab"
    return os.path.join(root, "bin", name)


def find_installs() -> dict[str, str]:
    """Find MATLAB installations, by release.

    The one on the PATH comes first, then the rest, newest first, from the
    standard places and those Calkit installed, a release in both being the
    one in a standard place.
    """
    roots = []
    on_path = shutil.which("matlab")
    if on_path is not None:
        roots.append(
            os.path.dirname(os.path.dirname(os.path.realpath(on_path)))
        )
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        patterns = [
            "/Applications/MATLAB_R*.app",
            os.path.join(home, "Applications", "MATLAB_R*.app"),
        ]
    elif sys.platform == "win32":
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        patterns = [os.path.join(program_files, "MATLAB", "R*")]
    else:
        patterns = [
            "/usr/local/MATLAB/R*",
            "/opt/MATLAB/R*",
            os.path.join(home, "MATLAB", "R*"),
        ]
    patterns.append(os.path.join(get_store_dir(), "releases", "R*"))
    for pattern in patterns:
        roots += sorted(glob.glob(pattern))
    found: dict[str, str] = {}
    for root in roots:
        release = get_release(root)
        if release is not None and release not in found:
            found[release] = root
    # Newest first, wherever each is, after the one on the PATH
    releases = sorted(found, reverse=True)
    on_path_release = get_release(roots[0]) if on_path else None
    if on_path_release in found:
        releases.remove(on_path_release)
        releases.insert(0, on_path_release)
    return {release: found[release] for release in releases}


def find_root(
    release: str | list[str] | None = None,
    products: list[str] | None = None,
) -> str:
    """Find a MATLAB installation: the newest a release spec allows, else
    the one on the PATH, else the newest.
    """
    installs = find_installs()
    if release:
        selected = select_release(release, installs)
        if selected is not None:
            return installs[selected]
        exact = get_exact_release(release)
        to_install = exact or select_release(release, get_known_releases())
        if to_install is None:
            raise ValueError(
                f"No MATLAB release is {format_release_spec(release)}"
            )
        cmd = get_mpm_cmd(to_install, normalize_products(products), None)
        if exact:
            message = f"MATLAB {exact} isn't installed; install it"
        else:
            message = (
                f"No MATLAB {format_release_spec(release)} is installed; "
                "install one"
            )
        raise ValueError(f"{message} with '{cmd}' (see {MPM_DOCS_URL})")
    if not installs:
        raise ValueError("MATLAB isn't installed")
    return next(iter(installs.values()))


def check_install(
    release: str | list[str] | None,
    products: list[str] | None,
    interactive: bool = False,
) -> str:
    """Make sure MATLAB, of a release a spec allows if given, with
    products, is here, offering to install what's missing with ``mpm`` if
    ``interactive``, and return its directory.

    Where none the spec allows is here, the newest it allows is offered.
    """
    products = normalize_products(products)
    exact = get_exact_release(release) if release else None
    if exact:
        products = check_products(products, exact)
    try:
        root: str | None = find_root(release, products)
        if not exact:
            products = check_products(products, get_release(str(root)))
        missing = get_missing_products(str(root), products)
    except ValueError:
        if not (interactive and release):
            raise
        root, missing = None, products
    if root is not None and not missing:
        return root
    # The release installed, or to install
    if root is not None:
        to_install = exact or get_release(str(root)) or "?"
    else:
        assert release
        to_install = exact or select_release(release, get_known_releases())
        if to_install is None:
            return find_root(release, products)
        if not exact:
            products = missing = check_products(products, to_install)
    if not (interactive and install_with_mpm(to_install, missing, root)):
        if root is None:
            root = find_root(release, products)
        raise ValueError(
            f"MATLAB {to_install} at {root} doesn't have "
            f"{', '.join(p.replace('_', ' ') for p in missing)}; install "
            f"with '{get_mpm_cmd(to_install, missing, root)}' "
            f"(see {MPM_DOCS_URL})"
        )
    return root if root is not None else find_root(to_install, products)


def get_missing_products(root: str, products: list[str]) -> list[str]:
    """Return the products an installation doesn't have, in any case,
    since they're only named as it names them when its release's list
    could be had.
    """
    installed = {p.lower() for p in get_installed_products(root)}
    return [p for p in products if p.lower() not in installed]


def get_path_root() -> str | None:
    """Return the directory of the MATLAB the PATH runs, if any, which for
    a wrapper script is the folder above the one it's in.
    """
    exe = shutil.which("matlab")
    if exe is None:
        return None
    return os.path.dirname(os.path.dirname(os.path.realpath(exe)))


def ask_release(exe: str, use_cache: bool = True) -> str | None:
    """Ask a MATLAB its release, which is slow, for one whose installation
    can't be read, e.g., one run by a wrapper script.

    The answer is kept for the executable as it is, by its size and
    modification time, since requirements are checked before every run.
    Without ``use_cache``, it's asked again, e.g., for a wrapper that now
    runs another release without having changed.
    """
    import json

    cache_fpath = os.path.join(get_store_dir(), "asked-releases.json")
    exe = os.path.abspath(exe)
    try:
        exe_stat = os.stat(exe)
        key = [exe_stat.st_size, exe_stat.st_mtime_ns]
    except OSError:
        key = None
    try:
        with open(cache_fpath, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    entry = cache.get(exe) if isinstance(cache, dict) else None
    if use_cache and isinstance(entry, dict) and entry.get("key") == key:
        return entry.get("release")
    try:
        out = subprocess.run(
            [exe, "-batch", "disp(version('-release'))"],
            capture_output=True,
            text=True,
            timeout=300,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.search(r"\b(\d{4}[ab])\b", out)
    release = f"R{found[1]}" if found else None
    # No answer could be, e.g., no license right now, so it's asked again
    if release is not None and key is not None:
        cache = cache if isinstance(cache, dict) else {}
        cache[exe] = {"key": key, "release": release}
        os.makedirs(os.path.dirname(cache_fpath), exist_ok=True)
        with open(cache_fpath, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
    return release


def check_path_install(
    release: str | list[str] | None,
    products: list[str] | None,
    interactive: bool = False,
    use_cache: bool = True,
) -> str:
    """Make sure the MATLAB on the PATH, which is what a stage running
    ``matlab`` itself gets, is of a release a spec allows if given, with
    products, offering to install missing products into it with ``mpm`` if
    ``interactive``, and return its directory.

    ``use_cache`` is for the release of one that has to be asked it, as
    :func:`ask_release` keeps it.

    Unlike a 'matlab' environment, nothing is found off the PATH, nor is
    the PATH changed.
    """
    products = normalize_products(products)
    root = get_path_root()
    if root is None:
        installs = find_installs()
        selected = (
            select_release(release, installs)
            if release
            else next(iter(installs), None)
        )
        where = (
            f"add {os.path.dirname(get_exe_path(installs[selected]))} to it"
            if selected
            else "install it"
        )
        raise ValueError(
            f"MATLAB isn't on the PATH; {where}, or use a 'matlab' "
            "environment, which finds it anywhere"
        )
    found = get_release(root)
    if found is None and release:
        found = ask_release(get_exe_path(root), use_cache=use_cache)
    if release and (found is None or not release_matches(found, release)):
        raise ValueError(
            f"MATLAB on the PATH is {found or 'of an unknown release'}, not "
            f"{format_release_spec(release)}; put one that is first on the "
            "PATH, or use a 'matlab' environment, which finds it anywhere"
        )
    products = check_products(products, found)
    # One whose products can't be read, e.g., run by a wrapper, is trusted
    if not os.path.isdir(os.path.join(root, "appdata", "products")):
        return root
    missing = get_missing_products(root, products)
    if missing and not (
        interactive and found and install_with_mpm(found, missing, root)
    ):
        cmd = get_mpm_cmd(found or "<release>", missing, root)
        raise ValueError(
            f"MATLAB {found or ''} on the PATH doesn't have "
            f"{', '.join(p.replace('_', ' ') for p in missing)}; install "
            f"with '{cmd}' (see {MPM_DOCS_URL})".replace("  ", " ")
        )
    return root


def get_installed_products(root: str) -> set[str]:
    """Read which products a MATLAB installation has, as ``mpm`` names
    them, without starting it.
    """
    products_dir = os.path.join(root, "appdata", "products")
    try:
        fnames = os.listdir(products_dir)
    except OSError:
        return set()
    names = set()
    for fname in fnames:
        found = re.match(r"^(.+?) \d+(\.\d+)* \S+\.xml$", fname)
        if found:
            names.add(re.sub(r"\s+", "_", found[1]))
    return names


def get_mpm_args(
    release: str, products: list[str], root: str | None
) -> list[str]:
    """Return ``mpm``'s arguments to install products into an installation,
    or a release into the store, where Calkit looks, since ``mpm``'s own
    default can need root and isn't a standard place.
    """
    destination = root or os.path.join(get_store_dir(), "releases", release)
    products = products if root else ["MATLAB"] + products
    return [
        "install",
        f"--release={release}",
        f"--destination={destination}",
        "--products",
    ] + products


def get_mpm_cmd(release: str, products: list[str], root: str | None) -> str:
    """Return the ``mpm`` command that installs a release or products."""
    args = get_mpm_args(release, products, root)
    args[2] = '--destination="' + args[2].split("=", 1)[1] + '"'
    return " ".join(["mpm"] + args)


def get_mpm_path() -> str:
    """Return the path of MathWorks' ``mpm``, downloading it into the store
    if it isn't there.
    """
    import requests

    urls = {
        ("Linux", "x86_64"): "https://www.mathworks.com/mpm/glnxa64/mpm",
        ("Darwin", "arm64"): "https://www.mathworks.com/mpm/maca64/mpm",
        ("Darwin", "x86_64"): "https://www.mathworks.com/mpm/maci64/mpm",
        ("Windows", "AMD64"): "https://www.mathworks.com/mpm/win64/mpm",
    }
    url = urls.get((platform.system(), platform.machine()))
    if url is None:
        raise ValueError(
            "mpm, which installs MATLAB, isn't available for this machine"
        )
    name = "mpm.exe" if sys.platform == "win32" else "mpm"
    fpath = os.path.join(get_store_dir(), "bin", name)
    if not os.path.isfile(fpath):
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        resp = requests.get(url, timeout=600)
        resp.raise_for_status()
        tmp_fpath = f"{fpath}.{os.getpid()}.tmp"
        with open(tmp_fpath, "wb") as f:
            f.write(resp.content)
        os.chmod(tmp_fpath, 0o755)
        os.replace(tmp_fpath, fpath)
    return fpath


def install_with_mpm(
    release: str, products: list[str], root: str | None
) -> bool:
    """Ask whether to install a MATLAB release, or products into an
    installation of it, with ``mpm``, and do it, returning whether it
    worked.
    """
    what = (
        f"{', '.join(p.replace('_', ' ') for p in products)} into MATLAB "
        f"{release}"
        if root
        else f"MATLAB {release}"
    )
    print(f"  {get_mpm_cmd(release, products, root)}")
    try:
        answer = input(f"Run this to install {what}? [Y/n] ").strip().lower()
    except EOFError:
        answer = "n"
    if answer not in ("", "y", "yes"):
        print("  Skipped.")
        return False
    cmd = [get_mpm_path()] + get_mpm_args(release, products, root)
    if subprocess.call(cmd) != 0:
        return False
    if root is None:
        print(
            f"  Activate MATLAB {release} with your license, e.g., by "
            "starting it once, before running with it."
        )
    return True


def get_run_cmd(root: str, code: str, wdir: str | None = None) -> list[str]:
    """Return the command that runs MATLAB code with an installation.

    A licensing launcher from MathWorks' GitHub Actions is used where it's
    beside MATLAB, since MATLAB itself needs a license there:
    ``matlab-batch`` with a batch licensing token, else
    ``run-matlab-command``, through which their run actions license public
    projects.
    """
    bin_dir = os.path.join(root, "bin")
    on_path = shutil.which("matlab")
    beside = on_path is not None and os.path.realpath(
        os.path.dirname(on_path)
    ) == os.path.realpath(bin_dir)
    launcher_names = ["matlab-batch"]
    if not os.environ.get("MLM_LICENSE_TOKEN"):
        launcher_names.insert(0, "run-matlab-command")
    for name in launcher_names:
        launcher = shutil.which(name)
        if launcher is not None and beside:
            return [launcher, code]
    return [
        get_exe_path(root),
        "-sd",
        os.path.abspath(wdir or "."),
        "-noFigureWindows",
        "-batch",
        code,
    ]

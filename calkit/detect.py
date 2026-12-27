"""Functionality for detecting inputs, outputs, and dependencies from scripts,
notebooks, and commands.
"""

from __future__ import annotations

import ast
import json
import os
import posixpath
import re
import shlex
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

import pathspec

NotebookLanguage = Literal["python", "julia", "r"]


def detect_python_script_io(
    script_path: str,
    wdir: str | None = None,
    project_dir: str = ".",
) -> dict[str, list[str]]:
    """Detect inputs and outputs from a Python script using static analysis.

    Paths are relative to the project, which is only read from
    ``project_dir``, so it needn't be the current directory.
    """
    inputs = []
    outputs = []
    file_path = os.path.join(project_dir, script_path)
    if not os.path.exists(file_path):
        return {"inputs": inputs, "outputs": outputs}
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()
    except UnicodeDecodeError:
        return {"inputs": inputs, "outputs": outputs}
    script_dir = os.path.dirname(script_path) if script_path else "."
    effective_wdir = wdir or "."
    return _detect_python_code_io(
        content,
        script_dir=script_dir,
        working_dir=effective_wdir,
        current_dir=effective_wdir,
    )


def detect_r_script_io(
    script_path: str,
    wdir: str | None = None,
) -> dict[str, list[str]]:
    """Detect inputs and outputs from an R script using regex patterns.

    Parameters
    ----------
    script_path : str
        Path to the R script file.
    wdir : str | None
        Working directory from which the script will be executed.
        Defaults to current directory.

    Returns
    -------
    dict[str, list[str]]
        Dictionary with 'inputs' and 'outputs' keys.
    """
    inputs = []
    outputs = []
    if not os.path.exists(script_path):
        return {"inputs": inputs, "outputs": outputs}
    try:
        with open(script_path, "r", encoding="utf-8") as f:
            content = f.read()
    except UnicodeDecodeError:
        return {"inputs": inputs, "outputs": outputs}
    script_dir = os.path.dirname(script_path) if script_path else "."
    effective_wdir = wdir or "."
    return _detect_r_code_io(
        content,
        script_dir=script_dir,
        wdir=effective_wdir,
        project_root=effective_wdir,
    )


def detect_julia_script_io(
    script_path: str,
    wdir: str | None = None,
) -> dict[str, list[str]]:
    """Detect inputs and outputs from a Julia script using regex patterns.

    Parameters
    ----------
    script_path : str
        Path to the Julia script file.
    wdir : str | None
        Working directory from which the script will be executed.
        Defaults to current directory.

    Returns
    -------
    dict[str, list[str]]
        Dictionary with 'inputs' and 'outputs' keys.
    """
    inputs = []
    outputs = []
    if not os.path.exists(script_path):
        return {"inputs": inputs, "outputs": outputs}
    try:
        with open(script_path, "r", encoding="utf-8") as f:
            content = f.read()
    except UnicodeDecodeError:
        return {"inputs": inputs, "outputs": outputs}
    script_dir = os.path.dirname(script_path) if script_path else "."
    effective_wdir = wdir or "."
    content = re.sub(r"#.*$", "", content, flags=re.MULTILINE)
    julia_vars = _extract_julia_string_assignments(content)
    include_pattern = r'include\s*\(\s*["\']([^"\']+\.jl)["\']\s*\)'
    include_matches = re.findall(include_pattern, content)
    for match in include_matches:
        if not os.path.isabs(match):
            full_path = os.path.join(script_dir, match)
            if os.path.exists(full_path):
                inputs.append(Path(os.path.relpath(full_path)).as_posix())
            elif _is_valid_project_path(match):
                inputs.append(Path(os.path.normpath(full_path)).as_posix())
    read_patterns = [
        r'open\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))\s*,\s*["\']r["\']',
        r'open\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))\s*\)',
        r'CSV\.(?:read|File)\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
        r'readdlm\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
        r'load\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
        r'JLD2?\.load\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
    ]
    write_patterns = [
        r'open\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))\s*,\s*["\']w["\']',
        r'open\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))\s*,\s*["\']a["\']',
        r'CSV\.write\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
        r'writedlm\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
        r'save\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
        r'JLD2?\.save\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
        r'savefig\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
    ]
    for pattern in read_patterns:
        matches = re.findall(pattern, content)
        for match in matches:
            resolved = _resolve_julia_path_expr(match, julia_vars)
            if resolved:
                inputs.append(resolved)
    for pattern in write_patterns:
        matches = re.findall(pattern, content)
        for match in matches:
            resolved = _resolve_julia_path_expr(match, julia_vars)
            if resolved:
                outputs.append(resolved)
    inputs = [p for p in inputs if _is_valid_project_path(p)]
    outputs = [p for p in outputs if _is_valid_project_path(p)]
    # Resolve paths relative to working directory
    inputs = _resolve_paths_to_wdir(inputs, script_dir, effective_wdir)
    outputs = _resolve_paths_to_wdir(outputs, script_dir, effective_wdir)
    inputs = list(dict.fromkeys(inputs))
    outputs = list(dict.fromkeys(outputs))
    return {"inputs": inputs, "outputs": outputs}


def detect_shell_script_io(
    script_path: str,
    wdir: str | None = None,
) -> dict[str, list[str]]:
    """Detect inputs and outputs from a shell script using regex patterns.

    Parameters
    ----------
    script_path : str
        Path to the shell script file.
    wdir : str | None
        Working directory from which the script will be executed.
        Defaults to current directory.

    Returns
    -------
    dict[str, list[str]]
        Dictionary with 'inputs' and 'outputs' keys.
    """
    inputs = []
    outputs = []
    if not os.path.exists(script_path):
        return {"inputs": inputs, "outputs": outputs}
    try:
        with open(script_path, "r", encoding="utf-8") as f:
            content = f.read()
    except UnicodeDecodeError:
        return {"inputs": inputs, "outputs": outputs}
    script_dir = os.path.dirname(script_path) if script_path else "."
    effective_wdir = wdir or "."
    content = re.sub(r"#.*$", "", content, flags=re.MULTILINE)
    # Output patterns (>> must come before > to avoid matching
    # the first > in >>)
    output_patterns = [
        r">>\s*(\S+)",  # append redirection
        r"(?<!>)>\s*(\S+)",  # single redirection, not part of '>>'
        r"\bcp\s+\S+\s+(\S+)",
        r"\bmv\s+\S+\s+(\S+)",
    ]
    for pattern in output_patterns:
        matches = re.findall(pattern, content)
        for match in matches:
            match = match.strip("\"'")
            outputs.append(match)
    # For input patterns, look for files with extensions after commands
    input_patterns = [
        r"<\s+(\S+)",
        r"\bcat\s+([\S\.]+)",
        r"\bhead\s+.*?([\S\.]+\.[\w]+)",
        r"\btail\s+.*?([\S\.]+\.[\w]+)",
        r"\bgrep\s+[^\s]+\s+([\S\.]+)",
        r"\bawk\s+[^\s]+\s+([\S\.]+)",
        r"\bsed\s+[^\s]+\s+([\S\.]+)",
        r"\bcut\s+[^\s]+\s+([\S\.]+)",
        r"\bsort\s+([\S\.]+)",
    ]
    for pattern in input_patterns:
        matches = re.findall(pattern, content)
        for match in matches:
            # Handle multiple files
            for file in match.split():
                file = file.strip("\"'").strip()
                if (
                    file
                    and not file.startswith("-")
                    and not file.startswith("/dev/")
                ):
                    inputs.append(file)
    inputs = [p for p in inputs if _is_valid_project_path(p)]
    outputs = [p for p in outputs if _is_valid_project_path(p)]
    # Resolve paths relative to working directory
    inputs = _resolve_paths_to_wdir(inputs, script_dir, effective_wdir)
    outputs = _resolve_paths_to_wdir(outputs, script_dir, effective_wdir)
    inputs = list(dict.fromkeys(inputs))
    outputs = list(dict.fromkeys(outputs))
    return {"inputs": inputs, "outputs": outputs}


def _resolve_paths_to_wdir(
    paths: list[str], script_dir: str, wdir: str
) -> list[str]:
    """Resolve paths from script directory to working directory.

    When a script is in a subdirectory (e.g., scripts/process.R),
    its relative paths should be resolved from the working directory
    where the command is executed, not from the script's directory.

    Parameters
    ----------
    paths : list[str]
        List of file paths detected in the script.
    script_dir : str
        Directory containing the script.
    wdir : str
        Working directory from which the script will be executed.

    Returns
    -------
    list[str]
        Paths resolved relative to wdir.
    """
    if script_dir == wdir or script_dir == ".":
        return paths
    resolved = []
    for path in paths:
        if os.path.isabs(path):
            # Absolute paths stay as-is (though they should be filtered already)
            resolved.append(path)
        else:
            # Path is relative - assume it's relative to wdir, not script_dir
            # Just pass it through as-is
            resolved.append(path)
    return resolved


def _extract_directory_changes(code: str, current_dir: str = ".") -> str:
    """Extract final working directory after all %cd and os.chdir() calls in
    code.

    Parameters
    ----------
    code : str
        Python code potentially containing %cd magic or os.chdir() calls.
    current_dir : str
        Starting directory for resolution.

    Returns
    -------
    str
        Final working directory after all changes.
    """
    working_dir = current_dir
    # Handle Jupyter %cd magic commands
    for line in code.split("\n"):
        stripped = line.strip()
        if stripped.startswith("%cd "):
            chdir_path = stripped[4:].strip()
            chdir_path = chdir_path.strip("'\"")
            if chdir_path:
                working_dir = os.path.normpath(
                    os.path.join(working_dir, chdir_path)
                )
    # Handle os.chdir() calls
    try:
        tree = ast.parse(code)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "os"
                        and node.func.attr == "chdir"
                        and len(node.args) >= 1
                    ):
                        chdir_path = _extract_string_from_node(node.args[0])
                        if chdir_path:
                            working_dir = os.path.normpath(
                                os.path.join(working_dir, chdir_path)
                            )
    except SyntaxError:
        pass
    return working_dir


def language_from_notebook(
    notebook_path: str, notebook: dict | None = None
) -> NotebookLanguage | None:
    """Detect notebook language from kernelspec metadata."""
    if notebook is None:
        if not os.path.exists(notebook_path):
            return
        try:
            with open(notebook_path, "r", encoding="utf-8") as f:
                notebook = json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return
    assert notebook is not None
    metadata = notebook.get("metadata", {})
    kernel_info = metadata.get("kernelspec", {})
    kernel_lang = kernel_info.get("language", "").lower()
    if "python" in kernel_lang:
        return "python"
    if "julia" in kernel_lang:
        return "julia"
    if kernel_lang == "r":
        return "r"
    return


def detect_jupyter_notebook_io(
    notebook_path: str,
    language: NotebookLanguage | None = None,
    wdir: str | None = None,
    project_dir: str = ".",
) -> dict[str, list[str]]:
    """Detect inputs and outputs from a Jupyter notebook.

    Extracts all code cells and passes them to the appropriate
    language-specific detection function. Detection functions handle
    variable tracking and directory changes across cells. Like for scripts,
    the notebook is read from ``project_dir``.
    """
    inputs = []
    outputs = []
    file_path = os.path.join(project_dir, notebook_path)
    if not os.path.exists(file_path):
        return {"inputs": inputs, "outputs": outputs}
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            nb = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {"inputs": inputs, "outputs": outputs}
    if language is None:
        detected = language_from_notebook(notebook_path, notebook=nb)
        language = detected if detected is not None else "python"
    code_cells = [
        cell for cell in nb.get("cells", []) if cell.get("cell_type") == "code"
    ]
    # Concatenate all code cells with newlines to preserve structure
    full_code = "\n".join(
        "".join(cell.get("source", []))
        if isinstance(cell.get("source", []), list)
        else cell.get("source", "")
        for cell in code_cells
    )
    notebook_dir = os.path.dirname(notebook_path) if notebook_path else "."
    effective_wdir = wdir or "."
    if language == "python":
        return _detect_python_code_io(
            full_code,
            script_dir=notebook_dir,
            working_dir=effective_wdir,
            current_dir=notebook_dir,
        )
    elif language == "julia":
        return _detect_julia_code_io(full_code, script_dir=notebook_dir)
    elif language == "r":
        return _detect_r_code_io(full_code, script_dir=notebook_dir)
    else:
        return {"inputs": [], "outputs": []}


def detect_latex_io(tex_path: str) -> dict[str, list[str]]:
    """Detect inputs and outputs from a LaTeX file using static analysis."""
    import calkit.latex

    def _resolve(name: str) -> str:
        return Path(os.path.normpath(os.path.join(tex_dir, name))).as_posix()

    inputs = []
    outputs = []
    if not os.path.exists(tex_path):
        return {"inputs": inputs, "outputs": outputs}
    # Get the directory of the LaTeX file for resolving relative references
    tex_dir = os.path.dirname(tex_path)
    try:
        with open(tex_path, "r", encoding="utf-8") as f:
            content = f.read()
    except UnicodeDecodeError:
        return {"inputs": inputs, "outputs": outputs}
    # Remove comments
    content = re.sub(r"(?<!\\)%.*$", "", content, flags=re.MULTILINE)
    # Define patterns with their handling types
    patterns = [
        (r"\\input\{([^}]+)\}", "tex"),
        (r"\\include\{([^}]+)\}", "tex"),
        (r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}", "file"),
        (r"\\bibliography\{([^}]+)\}", "bib"),
        (r"\\addbibresource\{([^}]+)\}", "bib"),
    ]
    for pattern, pattern_type in patterns:
        matches = re.findall(pattern, content)
        for match in matches:
            if pattern_type == "bib":
                files = [f.strip() for f in match.split(",")]
                for f in files:
                    if not f.endswith(".bib"):
                        f += ".bib"
                    # Resolve relative to the document directory
                    inputs.append(_resolve(f))
            elif pattern_type == "tex":
                filename = match
                if not filename.endswith(".tex"):
                    filename += ".tex"
                # Resolve relative to the document directory
                inputs.append(_resolve(filename))
            else:
                # Include graphics or other files
                # Resolve relative to the document directory
                inputs.append(_resolve(match))
    # Filter and deduplicate inputs, leaving out what Calkit writes beside
    # the document for its build
    managed_dir = _resolve(calkit.latex.COMPONENTS_DIR) + "/"
    inputs = [
        p
        for p in inputs
        if _is_valid_project_path(p)
        and p != _resolve(calkit.latex.STYLE_FNAME)
        and not p.startswith(managed_dir)
    ]
    # The patterns above miss everything LaTeX resolves by name rather than
    # by path: the document class, local style files, the bibliography
    # style, and figures written without an extension. Those come from
    # calkit.latex, which resolves against the project and follows the
    # files it finds, so a class that loads its own styles contributes
    # them too.
    inputs += calkit.latex.detect_inputs(tex_path)
    inputs = list(dict.fromkeys(inputs))
    return {"inputs": inputs, "outputs": outputs}


def detect_shell_command_io(command: str) -> dict[str, list[str]]:
    """Detect inputs and outputs from a shell command string."""
    from calkit.docker import extract_docker_run_inner_command

    inputs = []
    outputs = []
    analyzed_command = command
    inner_command = extract_docker_run_inner_command(command)
    if inner_command is not None:
        analyzed_command = " ".join(
            shlex.quote(part) for part in inner_command
        )
    input_redirects = re.findall(r"<\s*(\S+)", analyzed_command)
    inputs.extend([f.strip("\"'") for f in input_redirects])
    output_redirects = re.findall(r">>?\s*(\S+)", analyzed_command)
    outputs.extend([f.strip("\"'") for f in output_redirects])
    try:
        words = shlex.split(analyzed_command)
    except ValueError:
        words = analyzed_command.split()
    if words and words[0] in ["cp", "mv"]:
        operands = []
        for word in words[1:]:
            if word == "--":
                continue
            if word.startswith("-"):
                continue
            operands.append(word.strip("\"'"))
        if len(operands) >= 2:
            inputs.extend(operands[:-1])
            outputs.append(operands[-1])
    for i, word in enumerate(words):
        if word.startswith("-"):
            continue
        if "/" in word or "." in word:
            clean = word.strip("\"'")
            if _is_valid_project_path(clean):
                if i > 0 and words[0] in [
                    "cat",
                    "head",
                    "tail",
                    "grep",
                    "awk",
                    "sed",
                ]:
                    inputs.append(clean)
    inputs = [p for p in inputs if _is_valid_project_path(p)]
    outputs = [p for p in outputs if _is_valid_project_path(p)]
    inputs = list(dict.fromkeys(inputs))
    outputs = list(dict.fromkeys(outputs))
    return {"inputs": inputs, "outputs": outputs}


def _extract_string_from_node(node: ast.AST) -> str | None:
    """Extract a string value from an AST node if it's a constant string."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _is_os_path_join(node: ast.Call) -> bool:
    if isinstance(node.func, ast.Attribute):
        if node.func.attr == "join":
            value = node.func.value
            if isinstance(value, ast.Attribute):
                return (
                    value.attr == "path"
                    and isinstance(value.value, ast.Name)
                    and value.value.id == "os"
                )
    return False


def _resolve_join_call(
    node: ast.Call, variables: dict[str, str]
) -> str | None:
    parts: list[str] = []
    for arg in node.args:
        part = _resolve_path_expr(arg, variables)
        if part is None:
            return None
        parts.append(part)
    if not parts:
        return "."
    return os.path.join(*parts)


def _resolve_path_expr(node: ast.AST, variables: dict[str, str]) -> str | None:
    # Direct string literal
    path = _extract_string_from_node(node)
    if path:
        return path
    # Variable reference
    if isinstance(node, ast.Name) and node.id in variables:
        return variables[node.id]
    # Path composition with /, or strings joined with +
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, (ast.Div, ast.Add)):
            left = _resolve_path_expr(node.left, variables)
            right = _resolve_path_expr(node.right, variables)
            if left and right:
                if isinstance(node.op, ast.Add):
                    return left + right
                return os.path.join(left, right)
    # f-strings whose every part resolves
    if isinstance(node, ast.JoinedStr):
        pieces = []
        for value in node.values:
            if isinstance(value, ast.FormattedValue):
                piece = _resolve_path_expr(value.value, variables)
            else:
                piece = _extract_string_from_node(value)
            if piece is None:
                return None
            pieces.append(piece)
        return "".join(pieces) or None
    # Path attribute access
    if isinstance(node, ast.Attribute):
        if node.attr == "parent":
            base = _resolve_path_expr(node.value, variables)
            if base:
                if base in [".", ""]:
                    return ".."
                return os.path.dirname(base)
    # Call expressions
    if isinstance(node, ast.Call):
        if _is_os_path_join(node):
            return _resolve_join_call(node, variables)
        if isinstance(node.func, ast.Name) and node.func.id == "join":
            return _resolve_join_call(node, variables)
        if isinstance(node.func, ast.Name) and node.func.id == "Path":
            if not node.args:
                return "."
            return _resolve_join_call(node, variables)
        if isinstance(node.func, ast.Attribute):
            if node.func.attr == "joinpath":
                base = _resolve_path_expr(node.func.value, variables)
                if base:
                    parts = [base]
                    for arg in node.args:
                        part = _resolve_path_expr(arg, variables)
                        if part is None:
                            return None
                        parts.append(part)
                    return os.path.join(*parts)
            # Kept relative, since it's resolved from wherever the code runs,
            # not from here
            if node.func.attr in ["absolute", "resolve"]:
                return _resolve_path_expr(node.func.value, variables)
            if node.func.attr in ["cwd", "home"]:
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "Path"
                ):
                    return "." if node.func.attr == "cwd" else "~"
            # The home folder is kept as ~, since it's not this machine's
            if node.func.attr == "expanduser":
                if node.args:
                    return _resolve_path_expr(node.args[0], variables)
                return _resolve_path_expr(node.func.value, variables)
    return None


def _extract_variable_assignments(tree: ast.Module) -> dict[str, str]:
    """Extract simple string variable assignments from AST.

    Returns a dict mapping variable names to their string values.
    Only tracks direct assignments like: var = "path/to/file"
    """
    variables = {}

    def visit_statements(statements: list[ast.stmt]) -> None:
        for stmt in statements:
            if isinstance(stmt, ast.Assign):
                # Only handle simple single target assignments
                if len(stmt.targets) == 1:
                    target = stmt.targets[0]
                    if isinstance(target, ast.Name):
                        value = _resolve_path_expr(stmt.value, variables)
                        if value:
                            variables[target.id] = value
            elif isinstance(stmt, ast.AnnAssign):
                if (
                    isinstance(stmt.target, ast.Name)
                    and stmt.value is not None
                ):
                    value = _resolve_path_expr(stmt.value, variables)
                    if value:
                        variables[stmt.target.id] = value
            if isinstance(stmt, ast.If):
                visit_statements(stmt.body)
                visit_statements(stmt.orelse)
            elif isinstance(stmt, (ast.For, ast.While)):
                visit_statements(stmt.body)
                visit_statements(stmt.orelse)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                visit_statements(stmt.body)
            elif isinstance(stmt, ast.Try):
                visit_statements(stmt.body)
                visit_statements(stmt.orelse)
                visit_statements(stmt.finalbody)
                for handler in stmt.handlers:
                    visit_statements(handler.body)

    if isinstance(tree, ast.Module):
        visit_statements(tree.body)
    return variables


def _resolve_variable_in_call(
    node: ast.expr, variables: dict[str, str]
) -> str | None:
    """Try to resolve a file path from a call node that may reference a
    variable.

    Handles patterns like:
    - open(variable)
    - open("literal_path")
    - path_template.format(...)
    """
    # Direct path expression
    path = _resolve_path_expr(node, variables)
    if path:
        return path
    # For format calls: path_template.format(key=value) -> substitute template
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute):
            if node.func.attr == "format":
                # Get the string being formatted
                base_path = _resolve_variable_in_call(
                    node.func.value, variables
                )
                if base_path:
                    # Extract keyword arguments and substitute them
                    format_kwargs = {}
                    for keyword in node.keywords:
                        if keyword.arg:
                            value = _resolve_path_expr(
                                keyword.value, variables
                            )
                            if value:
                                format_kwargs[keyword.arg] = value
                    if format_kwargs:
                        try:
                            return base_path.format(**format_kwargs)
                        except (KeyError, ValueError):
                            # If format fails, return the template
                            return base_path
                    return base_path
    return None


def rewrite_paths(text: str, moves: dict[str, str]) -> tuple[str, list[str]]:
    """Point the paths a script or notebook names at new ones, e.g., data
    outside the project at its copy inside, returning the new text and the
    old paths that were found.

    A path is only found written out whole in one string, e.g.,
    ``"/data/runs/"``, not put together from pieces, and anything after it
    in the string is kept, e.g., a file in a moved folder. New paths can't
    have quotes or backslashes, which each kind of string escapes
    differently.
    """

    def relocate(match: re.Match, new: str, sep: str | None) -> str:
        rest: str = match[1]
        if sep is None:
            return new + rest
        # The rest of a Windows path gets slashes too, so it's found on
        # Linux, but not a backslash escaping the closing quote
        tail = "\\" if sep == "\\" and rest.endswith("\\") else ""
        return new + rest[: len(rest) - len(tail)].replace(sep, "/") + tail

    for new in moves.values():
        if re.search(r"['\"\\]", new):
            raise ValueError(f"{new} can't have quotes or backslashes")
    found = []
    # Longest first, so a file is moved as itself rather than with its folder
    for old in sorted(moves, key=len, reverse=True):
        count = 0
        # As written, with Windows separators escaped or as slashes, and
        # escaped again in a notebook's JSON
        seps: dict[str, str | None] = {}
        for written_sep in ("\\", "/", "\\" * 2, "\\" * 4):
            seps.setdefault(
                old.replace("\\", written_sep),
                written_sep if "\\" in old else None,
            )
        for written, sep in seps.items():
            text, n = re.subn(
                r"(?<=['\"])"
                + re.escape(written)
                + r"(?=[/\\'\"])([^'\"\n]*)",
                lambda m, new=moves[old], sep=sep: relocate(m, new, sep),
                text,
            )
            count += n
        if count:
            found.append(old)
    return text, found


def filter_covered_inputs(
    detected: Iterable[str], existing: Iterable[str]
) -> list[str]:
    """Drop detected paths an existing input already covers.

    A stage input can be a whole directory: with ``figures`` declared,
    everything inside it is already a dependency, so listing those files
    one by one adds noise without adding coverage -- and goes stale the
    moment one is renamed. An exact repeat of an existing input is covered
    by the same rule.

    Order is preserved, and duplicates within ``detected`` are dropped.
    """
    covered = {
        path.rstrip("/") for path in existing if isinstance(path, str) and path
    }
    out: list[str] = []
    for path in detected:
        if not isinstance(path, str) or not path:
            continue
        parts = path.rstrip("/").split("/")
        ancestors = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
        if any(ancestor in covered for ancestor in ancestors):
            continue
        out.append(path)
        covered.add(path.rstrip("/"))
    return out


def _is_valid_project_path(path: str) -> bool:
    """Check if a path is valid for a project dependency/output."""
    if not path:
        return False
    if path.startswith(("http://", "https://", "ftp://", "s3://", "gs://")):
        return False
    if os.path.isabs(path):
        return False
    if path.startswith(("/dev/", "/proc/", "/sys/", "~")):
        return False
    return True


def _detect_python_code_io(
    code: str,
    script_dir: str = ".",
    working_dir: str = ".",
    current_dir: str | None = None,
) -> dict[str, list[str]]:
    """Detect I/O from Python code string (used for notebook cells
    and scripts).

    Tracks os.chdir() calls and Jupyter %cd magic commands to maintain the
    effective working directory for resolving relative file paths. Supports
    variable tracking for paths defined in variables. All paths are normalized
    relative to the project root (current working directory).

    When analyzing notebook code, all cells should be concatenated
    into a single code string before calling this function. This
    ensures variable assignments defined in earlier cells are
    available for resolution in later cells.
    """
    inputs = []
    outputs = []
    current_dir = current_dir or working_dir
    import_dir = script_dir or "."
    # First pass: detect directory changes from %cd magic commands
    for line in code.split("\n"):
        stripped = line.strip()
        # Handle Jupyter %cd magic
        if stripped.startswith("%cd "):
            chdir_path = stripped[4:].strip()
            # Remove quotes if present
            chdir_path = chdir_path.strip("'\"")
            if chdir_path:
                current_dir = os.path.normpath(
                    os.path.join(current_dir, chdir_path)
                )
    # Remove Jupyter magic commands from code before parsing
    # (they are not valid Python syntax)
    code_for_parsing = "\n".join(
        line if not line.strip().startswith("%") else ""
        for line in code.split("\n")
    )

    try:
        tree = ast.parse(code_for_parsing)
    except SyntaxError:
        # If the code cannot be parsed, we cannot reliably detect directory
        # changes; keep the current working_dir unchanged.
        return {"inputs": inputs, "outputs": outputs}
    # Extract variable assignments for path tracking
    variables = _extract_variable_assignments(tree)
    # Second pass: identify all os.chdir() calls to track directory changes
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "os"
                    and node.func.attr == "chdir"
                    and len(node.args) >= 1
                ):
                    chdir_path = _resolve_variable_in_call(
                        node.args[0], variables
                    )
                    if chdir_path:
                        current_dir = os.path.normpath(
                            os.path.join(current_dir, chdir_path)
                        )

    def is_outside(path: str) -> bool:
        # Absolute, in the home folder, or climbing out of the project, on
        # any platform, since a script may come from another machine
        return path == ".." or bool(
            re.match(r"(/|\\|~|\.\./|[A-Za-z]:[\\/])", path)
        )

    # Helper to resolve a relative path back to project root
    def resolve_to_root(path: str) -> str:
        """Resolve a path from current_dir to project root."""
        # A path outside the project is kept as written, to say where it is
        if is_outside(path) and not path.startswith(".."):
            import ntpath
            import posixpath

            # Only drive and backslash-rooted paths are Windows ones, since
            # joining, e.g., '~' and a folder adds backslashes on Windows
            if re.match(r"[A-Za-z]:|\\", path):
                return ntpath.normpath(path)
            return posixpath.normpath(path.replace("\\", "/"))
        # Relative Windows paths, e.g., '..\\data.csv', are read the same on
        # any platform
        path = path.replace("\\", "/")
        base = current_dir
        if not is_outside(base):
            base = base.replace("\\", "/")
        full_path = os.path.normpath(os.path.join(base, path))
        if is_outside(base):
            return Path(full_path).as_posix()
        in_project = os.path.relpath(os.path.abspath(full_path))
        if is_outside(Path(in_project).as_posix()):
            return Path(in_project).as_posix()
        # Handle paths that reference parent directories
        # by computing the real path
        abs_path = os.path.abspath(full_path)
        project_root = os.path.abspath(working_dir)
        try:
            rel_path = os.path.relpath(abs_path, project_root)
        except ValueError:
            # If paths are on different drives (Windows), use normalized path
            rel_path = full_path
        # Always emit posix separators so downstream comparisons are stable
        # across platforms.
        rel_path = Path(rel_path).as_posix()
        # Strip leading ../ for paths outside project root
        while rel_path.startswith("../"):
            rel_path = rel_path[3:]
        return rel_path

    # Output methods for pandas-like objects
    output_methods = {
        "to_csv",
        "to_excel",
        "to_parquet",
        "to_feather",
        "to_pickle",
        "to_json",
        "to_hdf",
        "to_stata",
    }

    def read_folder(node: ast.Call) -> str | None:
        # The folder a glob or listing reads, up to its first wildcard
        func = node.func
        owner = func.value if isinstance(func, ast.Attribute) else None
        module = owner.id if isinstance(owner, ast.Name) else None
        name = func.attr if isinstance(func, ast.Attribute) else None
        if isinstance(func, ast.Name):
            name, module = func.id, "glob"
        if not node.args:
            return None
        arg = _resolve_variable_in_call(node.args[0], variables)
        if arg is None:
            return None
        if module == "glob" and name in ("glob", "iglob"):
            # The pattern may be relative to a root_dir
            for kw in node.keywords:
                if kw.arg == "root_dir":
                    root = _resolve_variable_in_call(kw.value, variables)
                    if root is None:
                        return None
                    arg = os.path.join(root, arg)
        elif module == "os" and name in ("listdir", "scandir", "walk"):
            return arg
        elif owner is not None and name in ("glob", "rglob"):
            # A Path's glob, with the pattern relative to it
            base = _resolve_path_expr(owner, variables)
            if base is None:
                return None
            # rglob matches at any depth, so it reads the whole folder
            if name == "rglob":
                return base
            arg = os.path.join(base, arg)
        else:
            return None
        wild = min(
            (i for i in (arg.find(c) for c in "*?[") if i >= 0),
            default=len(arg),
        )
        if wild == len(arg):
            return arg
        cut = max(arg.rfind("/", 0, wild), arg.rfind("\\", 0, wild))
        return arg[: max(cut, 1)] if cut >= 0 else "."

    # Third pass: extract I/O operations using current_dir
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            folder = read_folder(node)
            if folder is not None:
                inputs.append(resolve_to_root(folder))
                continue
        if isinstance(node, ast.Import):
            for alias in node.names:
                local_file = _resolve_python_import(alias.name, import_dir)
                if local_file:
                    inputs.append(local_file)
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.level == 0:
                local_file = _resolve_python_import(node.module, import_dir)
                if local_file:
                    inputs.append(local_file)
            elif node.level > 0:
                parent_dir = import_dir
                for _ in range(node.level - 1):
                    parent_dir = os.path.dirname(parent_dir)
                if node.module:
                    module_path = node.module.replace(".", os.sep)
                    local_file = _resolve_python_import(
                        module_path, parent_dir
                    )
                    if local_file:
                        inputs.append(local_file)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                func_name = node.func.id
                if func_name == "open" and len(node.args) >= 1:
                    path = _resolve_variable_in_call(node.args[0], variables)
                    if path:
                        mode = "r"
                        if len(node.args) >= 2:
                            mode_str = _extract_string_from_node(node.args[1])
                            if mode_str:
                                mode = mode_str
                        for keyword in node.keywords:
                            if keyword.arg == "mode":
                                mode_str = _extract_string_from_node(
                                    keyword.value
                                )
                                if mode_str:
                                    mode = mode_str
                        rel_path = resolve_to_root(path)
                        if "w" in mode or "a" in mode or "x" in mode:
                            outputs.append(rel_path)
                        else:
                            inputs.append(rel_path)
            elif isinstance(node.func, ast.Attribute):
                module = getattr(node.func.value, "id", None)
                if module and isinstance(module, str):
                    func = node.func.attr
                    if func in output_methods:
                        if len(node.args) >= 1:
                            path = _resolve_variable_in_call(
                                node.args[0], variables
                            )
                            if path:
                                outputs.append(resolve_to_root(path))
                        continue
                    if module == "pd" and func.startswith("read_"):
                        if len(node.args) >= 1:
                            path = _resolve_variable_in_call(
                                node.args[0], variables
                            )
                            if path:
                                inputs.append(resolve_to_root(path))
                    elif module in [
                        "df",
                        "data",
                        "frame",
                        "result",
                    ] and func.startswith("to_"):
                        if len(node.args) >= 1:
                            path = _resolve_variable_in_call(
                                node.args[0], variables
                            )
                            if path:
                                outputs.append(resolve_to_root(path))
                    elif module == "np" and func in [
                        "load",
                        "loadtxt",
                        "genfromtxt",
                        "fromfile",
                    ]:
                        if len(node.args) >= 1:
                            path = _resolve_variable_in_call(
                                node.args[0], variables
                            )
                            if path:
                                inputs.append(resolve_to_root(path))
                    elif module == "np" and func in [
                        "save",
                        "savetxt",
                        "savez",
                        "savez_compressed",
                    ]:
                        if len(node.args) >= 1:
                            path = _resolve_variable_in_call(
                                node.args[0], variables
                            )
                            if path:
                                outputs.append(resolve_to_root(path))
                    elif func == "savefig":
                        if len(node.args) >= 1:
                            path = _resolve_variable_in_call(
                                node.args[0], variables
                            )
                            if path:
                                outputs.append(resolve_to_root(path))
                # Handle chained method calls like ax.get_figure().savefig()
                # where node.func.value is itself a Call node
                elif isinstance(node.func.value, ast.Call):
                    func = node.func.attr
                    if func in output_methods:
                        if len(node.args) >= 1:
                            path = _resolve_variable_in_call(
                                node.args[0], variables
                            )
                            if path:
                                outputs.append(resolve_to_root(path))
                        continue
                    if func == "savefig":
                        if len(node.args) >= 1:
                            path = _resolve_variable_in_call(
                                node.args[0], variables
                            )
                            if path:
                                outputs.append(resolve_to_root(path))
    # Paths outside the project are reported apart, since they're data the
    # project lacks rather than inputs or outputs a stage can declare
    external_inputs, external_outputs = (
        list(
            dict.fromkeys(
                p
                for p in paths
                if is_outside(p)
                and not p.startswith(("/dev/", "/proc/", "/sys/"))
            )
        )
        for paths in (inputs, outputs)
    )
    inputs = [
        p
        for p in inputs
        if p not in (".", "")
        and not is_outside(p)
        and _is_valid_project_path(p)
    ]
    outputs = [
        p for p in outputs if not is_outside(p) and _is_valid_project_path(p)
    ]
    inputs = list(dict.fromkeys(inputs))
    outputs = list(dict.fromkeys(outputs))
    return {
        "inputs": inputs,
        "outputs": outputs,
        "external_inputs": external_inputs,
        "external_outputs": external_outputs,
    }


def _detect_julia_code_io(
    code: str, script_dir: str = "."
) -> dict[str, list[str]]:
    """Detect I/O from Julia code string (used for notebook cells)."""
    inputs = []
    outputs = []
    code = re.sub(r"#.*$", "", code, flags=re.MULTILINE)
    julia_vars = _extract_julia_string_assignments(code)
    include_pattern = r'include\s*\(\s*["\']([^"\']+\.jl)["\']\s*\)'
    include_matches = re.findall(include_pattern, code)
    for match in include_matches:
        if not os.path.isabs(match):
            full_path = os.path.join(script_dir, match)
            if os.path.exists(full_path):
                inputs.append(Path(os.path.relpath(full_path)).as_posix())
            elif _is_valid_project_path(match):
                inputs.append(Path(os.path.normpath(full_path)).as_posix())
    read_patterns = [
        r'open\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))\s*,\s*["\']r["\']',
        r'open\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))\s*\)',
        r'CSV\.(?:read|File)\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
        r'readdlm\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
    ]
    write_patterns = [
        r'open\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))\s*,\s*["\']w["\']',
        r'CSV\.write\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
        r'writedlm\s*\(\s*(?:["\']([^"\']+)["\']|([A-Za-z_][A-Za-z0-9_]*))',
    ]
    for pattern in read_patterns:
        matches = re.findall(pattern, code)
        for match in matches:
            resolved = _resolve_julia_path_expr(match, julia_vars)
            if resolved:
                inputs.append(resolved)
    for pattern in write_patterns:
        matches = re.findall(pattern, code)
        for match in matches:
            resolved = _resolve_julia_path_expr(match, julia_vars)
            if resolved:
                outputs.append(resolved)
    inputs = [p for p in inputs if _is_valid_project_path(p)]
    outputs = [p for p in outputs if _is_valid_project_path(p)]
    return {"inputs": inputs, "outputs": outputs}


def _resolve_python_import(
    module_name: str, search_dir: str = "."
) -> str | None:
    """Resolve a Python import to a local file path if it exists."""
    module_path = module_name.replace(".", os.sep)
    file_path = os.path.join(search_dir, module_path + ".py")
    if os.path.exists(file_path) and _is_valid_project_path(
        os.path.relpath(file_path)
    ):
        return Path(os.path.relpath(file_path)).as_posix()
    init_path = os.path.join(search_dir, module_path, "__init__.py")
    if os.path.exists(init_path) and _is_valid_project_path(
        os.path.relpath(init_path)
    ):
        return Path(os.path.relpath(init_path)).as_posix()
    return None


def _detect_r_code_io(
    code: str,
    script_dir: str = ".",
    wdir: str = ".",
    project_root: str = ".",
    _seen: set[str] | None = None,
) -> dict[str, list[str]]:
    """Detect I/O from R code string (used for scripts and notebook cells).

    Parameters
    ----------
    code : str
        R code content to analyze.
    script_dir : str
        Directory containing the script (for resolving source() includes).
    wdir : str
        Working directory from which the script is executed (for data file paths).
    project_root : str
        Directory that ``here::here()`` resolves against, i.e. the project
        root where the pipeline runs.
    _seen : set[str] | None
        Absolute paths of scripts already analyzed, used to guard against
        cycles when recursing into ``source()``d scripts.

    Returns
    -------
    dict[str, list[str]]
        Dictionary with 'inputs' and 'outputs' keys.
    """
    inputs = []
    outputs = []
    if _seen is None:
        _seen = set()
    code = re.sub(r"#.*$", "", code, flags=re.MULTILINE)
    r_vars = _extract_r_string_assignments(code)
    fig_dir = r_vars.get("fig_dir")
    # A path argument may be a here::here()/file.path() call, a quoted literal,
    # or a variable name that resolves to one of those
    path_expr = (
        r'(here::here\([^)]*\)|file\.path\([^)]*\)|"[^"]+"|\'[^\']+\'|'
        r"[A-Za-z_][A-Za-z0-9_]*)"
    )
    # Detect source() calls for R script includes, add them as inputs, and
    # recurse into them so their I/O is attributed to this stage
    for raw in re.findall(r"source\s*\(\s*" + path_expr, code):
        resolved = _resolve_r_path_expr(raw, r_vars)
        if not resolved or not resolved.lower().endswith(".r"):
            continue
        if os.path.isabs(resolved):
            continue
        # here::here() paths are relative to the project root; everything else
        # is resolved relative to the sourcing script's directory
        if raw.strip().startswith("here::here"):
            fs_path = os.path.join(project_root, resolved)
        else:
            fs_path = os.path.join(script_dir, resolved)
        if os.path.exists(fs_path):
            inputs.append(Path(os.path.relpath(fs_path)).as_posix())
        elif _is_valid_project_path(resolved):
            inputs.append(Path(os.path.normpath(fs_path)).as_posix())
        # Recurse into the sourced script if we can read it
        abs_path = os.path.abspath(fs_path)
        if os.path.exists(fs_path) and abs_path not in _seen:
            _seen.add(abs_path)
            try:
                with open(fs_path, "r", encoding="utf-8") as f:
                    sub_code = f.read()
            except (OSError, UnicodeDecodeError):
                sub_code = None
            if sub_code is not None:
                sub_dir = (
                    os.path.dirname(Path(os.path.relpath(fs_path)).as_posix())
                    or "."
                )
                sub_io = _detect_r_code_io(
                    sub_code,
                    script_dir=sub_dir,
                    wdir=wdir,
                    project_root=project_root,
                    _seen=_seen,
                )
                inputs.extend(sub_io["inputs"])
                outputs.extend(sub_io["outputs"])
    # Read patterns that capture variables, here::here()/file.path()
    # expressions, or literals
    read_funcs = [
        r"read\.(?:csv|table|delim|tsv)",
        r"readRDS",
        r"readLines",
        r"load",
        r"read_csv",
        r"read_tsv",
        r"read_delim",
        r"read_excel",
        r"fread",
    ]
    for func in read_funcs:
        for match in re.findall(func + r"\s*\(\s*" + path_expr, code):
            resolved = _resolve_r_path_expr(match, r_vars)
            if resolved:
                inputs.append(resolved)
    # Write functions where the path is the second positional argument
    second_arg_write_funcs = [
        r"write\.(?:csv|table)",
        r"saveRDS",
        r"write_csv",
        r"write_tsv",
        r"write_delim",
        r"write_excel\w*",
        r"writeLines",
        r"fwrite",
    ]
    for func in second_arg_write_funcs:
        pattern = func + r"\s*\(\s*[^,]+,\s*" + path_expr
        for match in re.findall(pattern, code):
            resolved = _resolve_r_path_expr(match, r_vars)
            if resolved:
                outputs.append(resolved)
    # Write functions where the path is the (only) first positional argument
    first_arg_write_funcs = [
        r"ggsave",
        r"sink",
        r"pdf",
        r"png",
        r"svg",
        r"svglite",
        r"jpeg",
        r"tiff",
        r"bmp",
        r"cairo_pdf",
        r"CairoPNG",
        r"CairoPDF",
    ]
    for func in first_arg_write_funcs:
        pattern = func + r"\s*\(\s*" + path_expr
        for match in re.findall(pattern, code):
            resolved = _resolve_r_path_expr(match, r_vars)
            if resolved:
                outputs.append(resolved)
    # Write functions whose path is passed as a named argument, regardless of
    # position (e.g. saveRDS(x, file = ...), pdf(file = ...), save(file = ...))
    named_arg_write_funcs = [
        r"write\.(?:csv|table)",
        r"saveRDS",
        r"save",
        r"write_csv",
        r"write_tsv",
        r"write_delim",
        r"write_excel\w*",
        r"writeLines",
        r"fwrite",
        r"ggsave",
        r"sink",
        r"pdf",
        r"png",
        r"svg",
        r"svglite",
        r"jpeg",
        r"tiff",
        r"bmp",
        r"cairo_pdf",
        r"CairoPNG",
        r"CairoPDF",
    ]
    for func in named_arg_write_funcs:
        pattern = (
            func + r"\s*\([^)]*\b(?:file|filename|path|con)\s*=\s*" + path_expr
        )
        for match in re.findall(pattern, code):
            resolved = _resolve_r_path_expr(match, r_vars)
            if resolved:
                outputs.append(resolved)
    # save_fig() writes into fig_dir when the path isn't already qualified
    save_fig_patterns = [
        r"save_fig\s*\(\s*[^,]+,\s*" + path_expr,
        r"save_fig\s*\([^)]*filename\s*=\s*" + path_expr,
    ]
    for pattern in save_fig_patterns:
        for match in re.findall(pattern, code):
            resolved = _resolve_r_path_expr(match, r_vars)
            if resolved:
                if fig_dir and not os.path.isabs(resolved):
                    fig_dir_norm = fig_dir.rstrip("/\\")
                    if not resolved.startswith(
                        (fig_dir_norm + os.sep, fig_dir_norm + "/")
                    ):
                        resolved = os.path.join(fig_dir, resolved)
                outputs.append(resolved)
    inputs = [p for p in inputs if _is_valid_project_path(p)]
    outputs = [p for p in outputs if _is_valid_project_path(p)]
    # Resolve paths relative to working directory
    inputs = _resolve_paths_to_wdir(inputs, script_dir, wdir)
    outputs = _resolve_paths_to_wdir(outputs, script_dir, wdir)
    # Normalize to POSIX separators for persistence/display, since paths built
    # from here::here()/file.path() use the host OS separator
    inputs = [Path(p).as_posix() for p in inputs]
    outputs = [Path(p).as_posix() for p in outputs]
    inputs = list(dict.fromkeys(inputs))
    outputs = list(dict.fromkeys(outputs))
    # A file produced within this stage is not an external input, even if it is
    # also read back (e.g. an intermediate written by one sourced script and
    # consumed by another)
    output_set = set(outputs)
    inputs = [p for p in inputs if p not in output_set]
    return {"inputs": inputs, "outputs": outputs}


def _extract_r_string_assignments(code: str) -> dict[str, str]:
    """Extract simple string assignments in R code.

    Captures both string-literal assignments (``x <- "path"``) and
    ``here::here()``/``file.path()`` assignments whose arguments are literals
    or previously assigned variables (``x <- here::here("a", "b")``).
    """
    assignments = {}
    pattern = re.compile(
        r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:<-|=)\s*[\"']([^\"']+)[\"']",
        flags=re.MULTILINE,
    )
    for name, value in pattern.findall(code):
        assignments[name] = value
    # Resolve here::here()/file.path() assignments using the literals above
    call_pattern = re.compile(
        r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:<-|=)\s*"
        r"(here::here\([^)]*\)|file\.path\([^)]*\))",
        flags=re.MULTILINE,
    )
    for name, expr in call_pattern.findall(code):
        resolved = _resolve_r_path_expr(expr, assignments)
        if resolved:
            assignments[name] = resolved
    return assignments


def _extract_r_string_vector_assignments(code: str) -> dict[str, list[str]]:
    """Extract character-vector assignments in R code.

    Captures assignments of the form ``x <- c("a", "b")`` so that a later
    ``pacman::p_load(char = x)`` can be resolved back to its package list.
    """
    assignments = {}
    pattern = re.compile(
        r"([A-Za-z_][A-Za-z0-9_.]*)\s*(?:<-|=)\s*c\(([^)]*)\)",
        flags=re.DOTALL,
    )
    for name, body in pattern.findall(code):
        strings = re.findall(r'["\']([a-zA-Z0-9._]+)["\']', body)
        if strings:
            assignments[name] = strings
    return assignments


def _resolve_r_package_args(
    call_args: str, vector_assignments: dict[str, list[str]]
) -> set[str]:
    """Resolve package names from a ``pacman::p_load()`` argument list.

    Handles quoted literals, inline ``c(...)`` vectors, bare (non-standard
    evaluation) names like ``p_load(dplyr, tidyr)``, and ``char = x`` where
    ``x`` is a character vector assigned earlier in the script.
    """
    packages = set()
    # Quoted strings are package names, whether passed directly or inside c()
    packages.update(re.findall(r'["\']([a-zA-Z0-9._]+)["\']', call_args))
    # char = <var> referencing a character-vector assignment
    for var in re.findall(r"char\s*=\s*([A-Za-z_][A-Za-z0-9_.]*)", call_args):
        packages.update(vector_assignments.get(var, []))
    # Bare names passed positionally; drop keyword arguments (install=, update=,
    # character.only=, etc.) and their values before collecting identifiers
    stripped = re.sub(r"[A-Za-z_][A-Za-z0-9_.]*\s*=\s*[^,]+", "", call_args)
    for token in re.findall(r"[A-Za-z_][A-Za-z0-9_.]*", stripped):
        # c() is the vector constructor, not a package; TRUE/FALSE are values
        if token not in {"c", "TRUE", "FALSE", "T", "F"}:
            packages.add(token)
    return packages


def _extract_julia_string_assignments(code: str) -> dict[str, str]:
    """Extract simple string assignments in Julia code."""
    assignments = {}
    pattern = re.compile(
        r"^\s*(?:const\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*[\"']([^\"']+)[\"']",
        flags=re.MULTILINE,
    )
    for name, value in pattern.findall(code):
        assignments[name] = value
    return assignments


def _resolve_julia_path_expr(
    match: tuple[str, str] | str,
    variables: dict[str, str],
) -> str | None:
    """Resolve a Julia path expression from a regex match."""
    if isinstance(match, tuple):
        literal, var = match
        if literal:
            return literal
        if var:
            return variables.get(var)
        return None
    return variables.get(match) or match


def _resolve_r_path_expr(expr: str, variables: dict[str, str]) -> str | None:
    """Resolve simple R path expressions.

    Handles quoted literals, variables, and ``file.path()``/``here::here()``
    calls whose arguments are literals or known variables.
    """
    expr = expr.strip()
    if not expr:
        return None
    if expr[0] in ['"', "'"] and expr[-1] == expr[0]:
        return expr[1:-1]
    if expr in variables:
        return variables[expr]
    for prefix in ("file.path", "here::here"):
        if expr.startswith(prefix):
            match = re.match(re.escape(prefix) + r"\((.*)\)", expr)
            if not match:
                return None
            args = [a.strip() for a in match.group(1).split(",") if a.strip()]
            if not args:
                return None
            parts = []
            for arg in args:
                if arg[0] in ['"', "'"] and arg[-1] == arg[0]:
                    parts.append(arg[1:-1])
                elif arg in variables:
                    parts.append(variables[arg])
                else:
                    return None
            return os.path.join(*parts)
    return None


def generate_stage_name(cmd: list[str]) -> str:
    """Generate a stage name from a command.

    Parameters
    ----------
    cmd : list[str]
        The full command as a list of strings.

    Returns
    -------
    str
        The generated stage name.
    """
    if not cmd:
        return "stage"
    first_arg = cmd[0]
    # Check if first arg is a script/notebook file
    script_extensions = [
        ".py",
        ".jl",
        ".m",
        ".ipynb",
        ".tex",
        ".sh",
        ".bash",
        ".zsh",
        ".R",
    ]
    if first_arg.lower().endswith((".typ", ".qmd", ".md")):
        # A document is named for its folder, since it's often main.typ or
        # index.md, or with none, for itself
        parent = os.path.basename(os.path.dirname(first_arg))
        stage_name = parent or os.path.splitext(os.path.basename(first_arg))[0]
    elif any(first_arg.endswith(ext) for ext in script_extensions):
        # Extract base name from the script/notebook path
        base_name = os.path.splitext(os.path.basename(first_arg))[0]
        stage_name = base_name
    elif first_arg == "python" and len(cmd) > 1 and cmd[1].endswith(".py"):
        # Special handling for python script.py - use the script
        # filename as base
        script_path = cmd[1]
        base_name = os.path.splitext(os.path.basename(script_path))[0]
        stage_name = base_name
    elif first_arg == "julia" and len(cmd) > 1 and cmd[1].endswith(".jl"):
        # Special handling for julia script.jl - use the script
        # filename as base
        script_path = cmd[1]
        base_name = os.path.splitext(os.path.basename(script_path))[0]
        stage_name = base_name
    elif first_arg == "matlab" and len(cmd) > 1 and cmd[1].endswith(".m"):
        # Special handling for matlab script.m - use the script
        # filename as base
        script_path = cmd[1]
        base_name = os.path.splitext(os.path.basename(script_path))[0]
        stage_name = base_name
    elif first_arg == "Rscript" and len(cmd) > 1 and cmd[1].endswith(".R"):
        # Special handling for Rscript - use the script filename as base
        script_path = cmd[1]
        base_name = os.path.splitext(os.path.basename(script_path))[0]
        stage_name = base_name
    else:
        # For commands (like "echo", "matlab", "julia", etc.)
        # Use the command name as the base
        stage_name = first_arg
        # Shell interpreters should not include their arguments in the name
        # (as those often contain inline scripts with special characters)
        if first_arg not in ["bash", "sh", "zsh"] and len(cmd) > 1:
            # For MATLAB commands, filter out -batch flag
            remaining_args = cmd[1:]
            if first_arg == "matlab" and "-batch" in remaining_args:
                remaining_args = [
                    arg for arg in remaining_args if arg != "-batch"
                ]

            if remaining_args:
                args_part = "-".join(remaining_args)
                stage_name += "-" + args_part
    # Convert to kebab-case
    stage_name = stage_name.replace("_", "-").lower()
    # Replace dots with dashes (except file extensions which are
    # already stripped)
    stage_name = stage_name.replace(".", "-")
    # Replace spaces with dashes
    stage_name = stage_name.replace(" ", "-")
    # Remove parentheses, slashes and other special characters
    # (including shell redirects)
    stage_name = re.sub(r"[(){}\[\]'\"><|&;/]", "", stage_name)
    # Consolidate multiple dashes into single dashes
    stage_name = re.sub(r"-+", "-", stage_name)
    # Remove leading/trailing dashes
    stage_name = stage_name.strip("-")
    # If any args include the .ipynb extension, add a -notebook suffix
    if any(arg.endswith(".ipynb") for arg in cmd):
        stage_name += "-notebook"
    return stage_name


def get_matlab_options(stage: dict) -> tuple[str, tuple[str, ...], str]:
    """Return what a MATLAB stage's dependencies are found with: its
    environment, its folders relative to here, and how they combine with the
    environment's, which stages with the same can be found together with.
    """
    # The stage's folders are relative to its wdir, and MATLAB's run from
    # here
    matlab_path = stage.get("matlab_path") or []
    matlab_path = tuple(
        posixpath.join(stage.get("wdir") or ".", p)
        for p in (
            [matlab_path] if isinstance(matlab_path, str) else matlab_path
        )
    )
    return (
        stage.get("environment", "_system"),
        matlab_path,
        stage.get("env_add_path") or "merge",
    )


def detect_io(
    stage: dict,
    matlab_deps: dict[str, list[str]] | None = None,
    matlab_fallback: bool = True,
    project_dir: str = ".",
) -> dict[str, list[str]]:
    """Detect inputs and outputs for a stage based on its kind.

    Parameters
    ----------
    stage : dict
        Stage configuration dictionary with 'kind', 'environment', and other
        stage-specific fields.
    matlab_deps : dict[str, list[str]] | None
        What MATLAB found MATLAB scripts need, by path, if already known.
    matlab_fallback : bool
        Whether MATLAB code is read statically if MATLAB can't run, which
        finds far fewer inputs, rather than raising ``RuntimeError``.
    project_dir : str
        Project folder, outside of which the code a Python, Julia, or shell
        script or a notebook imports, includes, or sources isn't followed.
        Inside it, that code is read too, in turn, along with what it reads
        and writes, as R's ``source()`` is.

    Returns
    -------
    dict[str, list[str]]
        Dictionary with 'inputs' and 'outputs' keys containing detected paths.
    """
    from calkit.matlab import detect_matlab_command_io, detect_matlab_script_io

    stage_kind = stage.get("kind")
    script_path = (
        stage.get("script_path")
        or stage.get("notebook_path")
        or stage.get("target_path")
    )
    environment = stage.get("environment", "_system")
    wdir = stage.get("wdir")
    io: dict[str, list[str]] | None = None
    if stage_kind == "python-script" and script_path:
        io = detect_python_script_io(script_path, wdir=wdir)
    elif stage_kind == "r-script" and script_path:
        return detect_r_script_io(script_path, wdir=wdir)
    elif stage_kind == "julia-script" and script_path:
        io = detect_julia_script_io(script_path, wdir=wdir)
    elif stage_kind == "shell-script" and script_path:
        io = detect_shell_script_io(script_path, wdir=wdir)
    elif stage_kind == "jupyter-notebook" and script_path:
        io = detect_jupyter_notebook_io(script_path, wdir=wdir)
    elif stage_kind == "latex" and script_path:
        return detect_latex_io(script_path)
    elif stage_kind in ("matlab-script", "matlab-command"):
        environment, matlab_path, env_add_path = get_matlab_options(stage)
        if stage_kind == "matlab-command":
            return detect_matlab_command_io(
                stage.get("command", ""),
                environment=environment,
                wdir=wdir or ".",
                matlab_path=list(matlab_path),
                env_add_path=env_add_path,
                fallback=matlab_fallback,
            )
        if script_path:
            return detect_matlab_script_io(
                script_path,
                environment=environment,
                wdir=wdir,
                matlab_path=list(matlab_path),
                env_add_path=env_add_path,
                matlab_deps=(matlab_deps or {}).get(script_path),
                fallback=matlab_fallback,
            )
    elif stage_kind == "shell-command":
        return _detect_command_scripts_io(
            stage.get("command", ""), wdir=wdir, project_dir=project_dir
        )
    # Return empty results for unsupported or unrecognized stage kinds
    if io is None:
        return {"inputs": [], "outputs": []}
    if script_path:
        followed = _detect_followed_io(
            str(stage_kind),
            script_path,
            io,
            wdir=wdir,
            project_dir=project_dir,
        )
        io = {
            key: list(dict.fromkeys(io.get(key, []) + followed.get(key, [])))
            for key in io | followed
        }
    return io


def _detect_command_scripts_io(
    command: str, wdir: str | None = None, project_dir: str = "."
) -> dict[str, list[str]]:
    """Detect inputs and outputs of a shell command and the scripts it runs,
    e.g., ``bash run.sh`` or ``uv run python fit.py``, which are inputs too.
    """
    io = detect_shell_command_io(command)
    kinds = {
        ".jl": "julia-script",
        ".py": "python-script",
        ".r": "r-script",
        ".sh": "shell-script",
    }
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        words = command.split()
    missing = []
    for word in dict.fromkeys(words):
        kind = kinds.get(os.path.splitext(word)[1].lower())
        path = Path(os.path.normpath(word)).as_posix()
        if (
            kind is None
            or word.startswith("-")
            or not _is_valid_project_path(word)
            or path in map(posixpath.normpath, io["outputs"])
        ):
            continue
        if not os.path.isfile(path):
            missing.append(path)
            continue
        io["inputs"] = [
            p for p in io["inputs"] if posixpath.normpath(p) != path
        ] + [path]
        found = detect_io(
            {"kind": kind, "script_path": path, "wdir": wdir},
            project_dir=project_dir,
        )
        for key, paths in found.items():
            io[key] = list(dict.fromkeys(io.get(key, []) + paths))
    if missing:
        io["missing_inputs"] = io.get("missing_inputs", []) + missing
    return io


def _detect_followed_io(
    kind: str,
    script_path: str,
    io: dict[str, list[str]],
    wdir: str | None = None,
    project_dir: str = ".",
) -> dict[str, list[str]]:
    """Detect the project's code a script or notebook imports, includes, or
    sources, following that code's in turn, and what it reads and writes.

    ``io`` is what was detected from the script itself. Sourced shell scripts
    that aren't there are in ``missing_inputs``.
    """

    def find_sourced(path: str) -> list[str]:
        # Sourced paths are relative to where the script runs
        try:
            with open(path, encoding="utf-8") as f:
                text = re.sub(r"#.*$", "", f.read(), flags=re.MULTILINE)
        except (OSError, UnicodeDecodeError):
            return []
        return [
            Path(p).as_posix()
            for p in (
                m.strip("\"'")
                for m in re.findall(
                    r"(?:^|[;&|])\s*(?:source|\.)\s+([^\s;&|)]+)",
                    text,
                    flags=re.MULTILINE,
                )
            )
            if "$" not in p
        ]

    root = os.path.realpath(project_dir)
    language = {
        "python-script": "python",
        "julia-script": "julia",
        "shell-script": "shell",
    }.get(kind)
    code = None
    if kind == "jupyter-notebook":
        try:
            with open(script_path, encoding="utf-8") as f:
                notebook = json.load(f)
        except (OSError, ValueError):
            return {}
        language = language_from_notebook(script_path, notebook) or "python"
        # A cell's source is a string or a list of lines
        code = "\n".join(
            "".join(cell.get("source", []))
            for cell in notebook.get("cells", [])
            if cell.get("cell_type") == "code"
        )
    if language == "python":
        if code is None:
            try:
                with open(script_path, encoding="utf-8") as f:
                    code = f.read()
            except (OSError, UnicodeDecodeError):
                return {}
        script_dir = os.path.dirname(script_path) or "."
        # A notebook runs in its own folder, and has no __file__
        in_notebook = kind == "jupyter-notebook"
        return _detect_python_imported_io(
            code,
            script_dir=script_dir,
            current_dir=script_dir if in_notebook else wdir or ".",
            working_dir=wdir or ".",
            root_dir=root,
            file_path=None if in_notebook else script_path,
        )
    if language not in ("julia", "shell"):
        return {}
    # Julia includes are found relative to the including file, already
    if language == "julia":
        queue = [p for p in io["inputs"] if p.endswith(".jl")]
    else:
        queue = find_sourced(script_path)
    detector = (
        detect_julia_script_io
        if language == "julia"
        else detect_shell_script_io
    )
    seen = {os.path.realpath(script_path)}
    inputs: list[str] = []
    outputs: list[str] = []
    missing: list[str] = []
    while queue:
        path = queue.pop(0)
        real = os.path.realpath(path)
        if real in seen or not real.startswith(root + os.sep):
            continue
        seen.add(real)
        if not os.path.isfile(path):
            if language == "shell" and _is_valid_project_path(path):
                missing.append(path)
            continue
        inputs.append(path)
        detected = detector(path, wdir=wdir)
        inputs += detected["inputs"]
        outputs += detected["outputs"]
        if language == "julia":
            queue += [p for p in detected["inputs"] if p.endswith(".jl")]
        else:
            queue += find_sourced(path)
    followed = {"inputs": inputs, "outputs": outputs}
    return followed | ({"missing_inputs": missing} if missing else {})


def _resolve_sys_path_dir(
    node: ast.expr, path: str | None, variables: dict[str, str]
) -> str | None:
    # A folder added to sys.path, which may be built from __file__
    if isinstance(node, ast.Name) and node.id == "__file__":
        return os.path.abspath(path) if path else None
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        base = _resolve_sys_path_dir(node.value, path, variables)
        return os.path.dirname(base) if base else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _resolve_sys_path_dir(node.left, path, variables)
        right = _resolve_sys_path_dir(node.right, path, variables)
        return os.path.join(left, right) if left and right else None
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in (
            "resolve",
            "absolute",
        ):
            return _resolve_sys_path_dir(func.value, path, variables)
        args = []
        for arg in node.args:
            resolved = _resolve_sys_path_dir(arg, path, variables)
            if resolved is None:
                return None
            args.append(resolved)
        name = ast.unparse(func)
        if args and name in ("os.path.dirname", "dirname"):
            return os.path.dirname(args[0])
        if args and name in (
            "os.path.join",
            "join",
            "Path",
            "pathlib.Path",
        ):
            return os.path.join(*args)
        if args and name in ("os.path.abspath", "os.path.realpath", "str"):
            return args[0]
    return _resolve_path_expr(node, variables)


def _get_sys_path_dirs(
    tree: ast.Module, path: str | None, current_dir: str
) -> list[str]:
    # Folders added to sys.path, relative to here
    variables = _extract_variable_assignments(tree)
    dirs = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("insert", "append")
            and ast.unparse(node.func.value) == "sys.path"
            and node.args
        ):
            continue
        found = _resolve_sys_path_dir(node.args[-1], path, variables)
        if found is None:
            continue
        try:
            found = os.path.relpath(os.path.join(current_dir, found))
        except ValueError:
            continue
        dirs.append(Path(found).as_posix())
    return dirs


def _detect_python_imported_io(
    code: str,
    script_dir: str,
    current_dir: str,
    working_dir: str,
    root_dir: str,
    file_path: str | None = None,
) -> dict[str, list[str]]:
    """Detect the project's modules Python code imports, following their
    imports in turn, and what they read and write.

    Modules are found where Python finds them: the script's folder, those
    the code adds to ``sys.path``, and for a relative import, the importing
    module's package. Those not under ``root_dir`` aren't followed.
    """

    def parse(code: str) -> ast.Module | None:
        # Notebook magics and shell escapes aren't Python
        try:
            return ast.parse(
                "\n".join(
                    "" if line.strip().startswith(("%", "!")) else line
                    for line in code.split("\n")
                )
            )
        except SyntaxError:
            return None

    def find_modules(
        tree: ast.Module, module_dir: str, search_dirs: list[str]
    ) -> list[str]:
        names: list[tuple[str, list[str]]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names += [(alias.name, search_dirs) for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                dirs = search_dirs
                if node.level:
                    base = module_dir
                    for _ in range(node.level - 1):
                        base = os.path.normpath(os.path.join(base, ".."))
                    dirs = [base]
                prefix = node.module or ""
                if prefix:
                    names.append((prefix, dirs))
                # A name imported from a package may be a module in it
                names += [
                    (".".join(filter(None, [prefix, alias.name])), dirs)
                    for alias in node.names
                    if alias.name != "*"
                ]
        paths = []
        for name, dirs in names:
            parts = name.split(".")
            # Importing a submodule runs each package above it
            for search_dir in dirs:
                found = [
                    _resolve_python_import(".".join(parts[:i]), search_dir)
                    for i in range(1, len(parts) + 1)
                ]
                if any(found):
                    paths += [p for p in found if p]
                    break
        return paths

    tree = parse(code)
    if tree is None:
        return {}
    search_dirs = [script_dir] + _get_sys_path_dirs(
        tree, file_path, current_dir
    )
    seen = {os.path.realpath(file_path)} if file_path else set()
    found: dict[str, list[str]] = {
        "inputs": [],
        "outputs": [],
        "external_inputs": [],
        "external_outputs": [],
    }
    queue = find_modules(tree, script_dir, search_dirs)
    while queue:
        path = queue.pop(0)
        real = os.path.realpath(path)
        if real in seen or not real.startswith(root_dir + os.sep):
            continue
        seen.add(real)
        found["inputs"].append(path)
        try:
            with open(path, encoding="utf-8") as f:
                module_code = f.read()
        except (OSError, UnicodeDecodeError):
            continue
        module_tree = parse(module_code)
        if module_tree is None:
            continue
        module_dir = os.path.dirname(path) or "."
        # sys.path is shared, so a folder one module adds serves the rest
        search_dirs += [
            d
            for d in _get_sys_path_dirs(module_tree, path, current_dir)
            if d not in search_dirs
        ]
        detected = _detect_python_code_io(
            module_code,
            script_dir=module_dir,
            working_dir=working_dir,
            current_dir=current_dir,
        )
        # Its imports, e.g., back to the script, are found apart
        for key in found:
            found[key] += [
                p
                for p in detected.get(key) or []
                if key != "inputs" or os.path.realpath(p) not in seen
            ]
        queue += find_modules(module_tree, module_dir, search_dirs)
    return found


def _is_stdlib_module(module_name: str) -> bool:
    """Check if a module is part of the Python standard library."""
    # Get the base module name (before any dots)
    base_module = module_name.split(".")[0]

    # Known stdlib modules that might not be detected by other methods
    stdlib_modules = (
        set(sys.stdlib_module_names)
        if hasattr(sys, "stdlib_module_names")
        else set()
    )

    if base_module in stdlib_modules:
        return True

    # Additional check for common stdlib modules
    common_stdlib = {
        "os",
        "sys",
        "re",
        "json",
        "math",
        "datetime",
        "time",
        "random",
        "collections",
        "itertools",
        "functools",
        "pathlib",
        "subprocess",
        "typing",
        "io",
        "copy",
        "pickle",
        "csv",
        "sqlite3",
        "unittest",
        "logging",
        "argparse",
        "configparser",
        "email",
        "urllib",
        "http",
        "html",
        "xml",
        "hashlib",
        "base64",
        "tempfile",
        "shutil",
        "glob",
        "fnmatch",
        "contextlib",
        "abc",
        "dataclasses",
        "enum",
        "decimal",
        "fractions",
        "statistics",
        "platform",
        "socket",
        "ssl",
        "asyncio",
        "concurrent",
        "multiprocessing",
        "threading",
        "queue",
        "warnings",
    }

    return base_module in common_stdlib


_PYTHON_IMPORT_TO_DISTRIBUTION = {
    "sklearn": "scikit-learn",
    "skimage": "scikit-image",
    "cv2": "opencv-python",
    "PIL": "Pillow",
    "bs4": "beautifulsoup4",
    "yaml": "PyYAML",
    "dateutil": "python-dateutil",
    "dotenv": "python-dotenv",
    "serial": "pyserial",
    "git": "GitPython",
}


def _is_local_module(module_name: str, search_dirs: list[str]) -> bool:
    # The full name finds a module in a folder without an __init__.py, and
    # such a folder is itself a package if it has modules in it
    return any(
        _resolve_python_import(name, search_dir)
        for search_dir in search_dirs
        for name in (module_name.split(".")[0], module_name)
    ) or any(
        any(Path(search_dir, *module_name.split(".")).glob("*.py"))
        for search_dir in search_dirs
    )


def detect_python_dependencies(
    script_path: str | None = None,
    code: str | None = None,
) -> list[str]:
    """Detect non-stdlib dependencies from a Python script or code string.

    The project's own modules and packages are left out when ``script_path``
    says where Python would look for them.

    Parameters
    ----------
    script_path : str | None
        Path to Python script. Either this or code must be provided.
    code : str | None
        Python code string. Either this or script_path must be provided. With
        both, ``code`` is read as if it were at ``script_path``.

    Returns
    -------
    list[str]
        List of non-stdlib package names.
    """
    if script_path is None and code is None:
        raise ValueError("Either script_path or code must be provided")
    if code is None:
        assert script_path is not None  # Type guard
        if not os.path.exists(script_path):
            return []
        try:
            with open(script_path, "r", encoding="utf-8") as f:
                code = f.read()
        except (UnicodeDecodeError, IOError):
            return []
    assert code is not None  # Type guard
    dependencies = set()
    # Strip IPython magic commands (line magics like %matplotlib and
    # cell magics like %%timeit) as they are not valid Python syntax
    lines = code.split("\n")
    cleaned_lines = []
    in_cell_magic = False
    for line in lines:
        stripped = line.strip()
        # Check for cell magic start (%%...)
        if stripped.startswith("%%"):
            in_cell_magic = True
            continue
        # If we're in a cell magic block, skip until we hit a blank line
        # or a line that doesn't look like it's part of the magic
        if in_cell_magic:
            if stripped == "" or not line.startswith((" ", "\t")):
                in_cell_magic = False
            else:
                continue
        # Skip line magics (%...)
        if stripped.startswith("%"):
            continue
        cleaned_lines.append(line)
    cleaned_code = "\n".join(cleaned_lines)
    try:
        tree = ast.parse(cleaned_code)
    except SyntaxError:
        return []
    # Python searches the script's folder and those the code adds to sys.path
    search_dirs = []
    if script_path is not None:
        script_dir = os.path.dirname(script_path)
        # A notebook runs in its own folder
        in_notebook = script_path.endswith(".ipynb")
        search_dirs = [script_dir] + _get_sys_path_dirs(
            tree, script_path, script_dir or "." if in_notebook else "."
        )
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                module_name = alias.name
                if not _is_stdlib_module(module_name) and not _is_local_module(
                    module_name, search_dirs
                ):
                    # Get the top-level package name
                    top_level = module_name.split(".")[0]
                    dependencies.add(
                        _PYTHON_IMPORT_TO_DISTRIBUTION.get(
                            top_level, top_level
                        )
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.level == 0:
                module_name = node.module
                # The imported names may be modules in a local folder
                if not (
                    _is_stdlib_module(module_name)
                    or _is_local_module(module_name, search_dirs)
                    or all(
                        _is_local_module(
                            f"{module_name}.{alias.name}", search_dirs
                        )
                        for alias in node.names
                    )
                ):
                    top_level = module_name.split(".")[0]
                    dependencies.add(
                        _PYTHON_IMPORT_TO_DISTRIBUTION.get(
                            top_level, top_level
                        )
                    )
    return sorted(list(dependencies))


def detect_r_dependencies(
    script_path: str | None = None,
    code: str | None = None,
) -> list[str]:
    """Detect package dependencies from an R script or code string.

    Parameters
    ----------
    script_path : str | None
        Path to R script. Either this or code must be provided.
    code : str | None
        R code string. Either this or script_path must be provided.

    Returns
    -------
    list[str]
        List of R package names.
    """
    if script_path is None and code is None:
        raise ValueError("Either script_path or code must be provided")
    if code is None:
        assert script_path is not None  # Type guard
        if not os.path.exists(script_path):
            return []
        try:
            with open(script_path, "r", encoding="utf-8") as f:
                code = f.read()
        except (UnicodeDecodeError, IOError):
            return []
    assert code is not None  # Type guard
    dependencies = set()
    # Remove comments
    code = re.sub(r"#.*$", "", code, flags=re.MULTILINE)
    # Patterns for library() and require() calls
    patterns = [
        r'library\s*\(\s*["\']?([a-zA-Z0-9._]+)["\']?\s*\)',
        r'require\s*\(\s*["\']?([a-zA-Z0-9._]+)["\']?\s*\)',
    ]
    for pattern in patterns:
        matches = re.findall(pattern, code)
        dependencies.update(matches)
    # requireNamespace()/loadNamespace() take the package as a string and are
    # commonly used to guard optional installs (e.g. pacman/here bootstrapping)
    dependencies.update(
        re.findall(
            r'(?:require|load)Namespace\s*\(\s*["\']([a-zA-Z0-9._]+)["\']',
            code,
        )
    )
    # Qualified calls like pkg::fn() or pkg:::fn() reference a package without
    # ever attaching it, so the package itself is still a dependency
    dependencies.update(re.findall(r"\b([a-zA-Z][a-zA-Z0-9._]*)\s*:::?", code))
    # pacman::p_load() loads (and optionally installs) packages dynamically; its
    # arguments may be bare names, quoted strings, or a character vector passed
    # via char=, possibly referencing a variable assigned earlier in the script
    vector_assignments = _extract_r_string_vector_assignments(code)
    for call_args in re.findall(
        r"p_load\s*\(((?:[^()]|\([^()]*\))*)\)", code, flags=re.DOTALL
    ):
        dependencies.update(
            _resolve_r_package_args(call_args, vector_assignments)
        )
    # Filter out base R packages
    base_packages = {
        "base",
        "compiler",
        "datasets",
        "graphics",
        "grDevices",
        "grid",
        "methods",
        "parallel",
        "splines",
        "stats",
        "stats4",
        "tcltk",
        "tools",
        "utils",
    }
    dependencies = {pkg for pkg in dependencies if pkg not in base_packages}
    return sorted(list(dependencies))


def detect_julia_dependencies(
    script_path: str | None = None,
    code: str | None = None,
    script_dir: str | None = None,
    project_dir: str = ".",
) -> list[str]:
    """Detect package dependencies from a Julia script or code string.

    Julia's ``include`` splices a file in as source text, so any package used
    by an included file must be declared by the project that includes it.
    Includes with a literal path that resolve inside the project are therefore
    followed. Ones pointing outside it are not, since that code declares its
    dependencies in its own project file, e.g., a package's own source in the
    depot reached via ``pkgdir``.

    Parameters
    ----------
    script_path : str | None
        Path to Julia script. Either this or code must be provided.
    code : str | None
        Julia code string. Either this or script_path must be provided.
    script_dir : str | None
        Directory the code came from, against which its includes resolve.
        Only used with ``code``; defaults to ``project_dir``.
    project_dir : str
        Project root, outside of which includes are not followed.

    Returns
    -------
    list[str]
        List of Julia package names.
    """

    def parse_dependencies(code: str) -> set[str]:
        deps = set()
        # Both `using` and `import` load a package, either can start a line or
        # follow a semicolon, and either can be prefixed by macros, e.g.,
        # `@everywhere using Foo`
        clauses = re.findall(
            r"(?:^|;)[ \t]*(?:@[A-Za-z_][A-Za-z0-9_!]*[ \t]+)*"
            r"(?:using|import)[ \t]+([^\n;]+)",
            code,
            flags=re.MULTILINE,
        )
        for clause in clauses:
            # In `using Foo: bar, baz` only what precedes the colon is a
            # package
            clause = clause.split(":")[0]
            for part in clause.split(","):
                # Drop an `as` alias, e.g., `import Foo as F`
                name = re.split(r"\s+as\s+", part.strip())[0].strip()
                # A leading dot means a module local to this file, not a
                # package
                if not name or name.startswith("."):
                    continue
                # Submodules like `Foo.Bar` come from the `Foo` package
                name = name.split(".")[0]
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_!]*", name):
                    continue
                if name in ("Base", "Core", "Main"):
                    continue
                deps.add(name)
        return deps

    def find_includes(code: str, from_dir: str) -> list[str]:
        paths = []
        for match in re.findall(
            r'include\s*\(\s*["\']([^"\']+\.jl)["\']\s*\)', code
        ):
            if os.path.isabs(match):
                continue
            path = os.path.realpath(os.path.join(from_dir, match))
            if not path.startswith(root + os.sep) or not os.path.isfile(path):
                continue
            paths.append(path)
        return paths

    def read(path: str) -> str | None:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read()
        except (UnicodeDecodeError, IOError):
            return None

    if script_path is None and code is None:
        raise ValueError("Either script_path or code must be provided")
    root = os.path.realpath(project_dir)
    if code is None:
        assert script_path is not None  # Type guard
        if not os.path.exists(script_path):
            return []
        code = read(script_path)
        if code is None:
            return []
        from_dir = os.path.dirname(script_path) or "."
        seen = {os.path.realpath(script_path)}
    else:
        from_dir = script_dir if script_dir is not None else project_dir
        seen = set()
    # Remove comments
    code = re.sub(r"#.*$", "", code, flags=re.MULTILINE)
    dependencies = parse_dependencies(code)
    # Walk the include tree, resolving each file's includes against its own
    # directory the way Julia does
    queue = find_includes(code, from_dir)
    while queue:
        path = queue.pop(0)
        if path in seen:
            continue
        seen.add(path)
        included = read(path)
        if included is None:
            continue
        included = re.sub(r"#.*$", "", included, flags=re.MULTILINE)
        dependencies |= parse_dependencies(included)
        queue += find_includes(included, os.path.dirname(path))
    return sorted(list(dependencies))


def detect_dependencies_from_notebook(
    notebook_path: str,
    language: NotebookLanguage | None = None,
) -> list[str]:
    """Detect dependencies from a Jupyter notebook.

    Parameters
    ----------
    notebook_path : str
        Path to the notebook.
    language : Literal["python", "julia", "r"] | None
        Language of the notebook. If None, will be detected from metadata.

    Returns
    -------
    list[str]
        List of package/module names.
    """
    if not os.path.exists(notebook_path):
        return []
    try:
        with open(notebook_path, "r", encoding="utf-8") as f:
            nb = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return []
    # Detect language if not provided
    if language is None:
        detected = language_from_notebook(notebook_path, notebook=nb)
        language = detected if detected is not None else "python"
    # Collect all code from cells
    code_cells = [
        cell for cell in nb.get("cells", []) if cell.get("cell_type") == "code"
    ]
    all_code = []
    for cell in code_cells:
        source = cell.get("source", [])
        if isinstance(source, list):
            all_code.append("".join(source))
        else:
            all_code.append(source)
    combined_code = "\n".join(all_code)
    # Detect dependencies based on language
    if language == "python":
        return detect_python_dependencies(
            script_path=notebook_path, code=combined_code
        )
    elif language == "julia":
        return detect_julia_dependencies(
            code=combined_code,
            script_dir=os.path.dirname(notebook_path) or ".",
        )
    elif language == "r":
        return detect_r_dependencies(code=combined_code)
    return []


def create_python_requirements_file(
    dependencies: list[str],
    output_path: str,
) -> None:
    """Create a requirements.txt file from a list of dependencies.

    Parameters
    ----------
    dependencies : list[str]
        List of package names.
    output_path : str
        Path where the requirements.txt should be created.
    """
    from calkit.environments import create_python_requirements_content

    output_dir = os.path.dirname(output_path)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
    with open(output_path, "w") as f:
        f.write(create_python_requirements_content(dependencies))


def create_julia_project_file(
    dependencies: list[str],
    output_path: str,
    project_name: str = "environment",
) -> None:
    """Create a Julia Project.toml file from a list of dependencies.

    Parameters
    ----------
    dependencies : list[str]
        List of package names.
    output_path : str
        Path where the Project.toml should be created.
    project_name : str
        Name of the Julia project.
    """
    from calkit.environments import create_julia_project_file_content

    output_dir = os.path.dirname(output_path)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
    with open(output_path, "w") as f:
        f.write(create_julia_project_file_content(dependencies, project_name))


def create_r_description_file(
    dependencies: list[str],
    output_path: str,
) -> None:
    """Create a simple R DESCRIPTION file listing dependencies.

    This creates a minimal DESCRIPTION file that renv can work with.

    Parameters
    ----------
    dependencies : list[str]
        List of R package names.
    output_path : str
        Path where the DESCRIPTION should be created.
    """
    from calkit.environments import create_r_description_content

    output_dir = os.path.dirname(output_path)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
    with open(output_path, "w") as f:
        f.write(create_r_description_content(dependencies))


# Figure/dataset auto-detection
# A file is only treated as an auto-detected figure or dataset when it lives in
# a directory whose name signals its kind. These sets are intentionally narrow
# (and kept in sync with the Calkit hub) so we don't flag arbitrary images or
# data files scattered around a repository.
FIGURE_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".pdf",
    ".eps",
    ".tiff",
    ".tif",
}
FIGURE_DIRS = {"figures", "figure", "figs", "fig", "plots", "plot", "images"}
DATASET_EXTENSIONS = {
    ".csv",
    ".h5",
    ".hdf5",
    ".parquet",
    ".nc",
    ".zarr",
    ".feather",
    ".arrow",
    ".avro",
    ".json",
    ".jsonl",
    ".ndjson",
}
DATA_DIRS = {"data", "datasets", "dataset"}
RESULT_DIRS = {"results", "result"}
RESULT_EXTENSIONS = {
    ".json",
    ".toml",
    ".csv",
    ".tsv",
    ".yaml",
    ".yml",
    ".parquet",
    ".h5",
    ".hdf5",
    ".txt",
    ".html",
}
TABLE_EXTENSIONS = {
    ".csv",
    ".tsv",
    ".parquet",
    ".xlsx",
    ".xls",
    ".feather",
    ".arrow",
}
PRESENTATION_DIRS = {"presentations", "presentation", "slides", "talks"}
PRESENTATION_EXTENSIONS = {".pdf", ".pptx", ".key"}
# Files that look like a presentation regardless of which directory they live in.
PRESENTATION_NAMES = {
    "slides.pdf",
    "slides.pptx",
    "slides.key",
    "presentation.pdf",
    "presentation.pptx",
    "presentation.key",
    "talk.pdf",
}

DETECTION_IGNORE_FPATH = os.path.join(".calkit", "ignore")


def load_detection_ignore(wdir: str | None = None) -> pathspec.PathSpec | None:
    """Load ``.calkit/ignore`` artifact detection exclusions."""
    import pathspec

    fpath = DETECTION_IGNORE_FPATH
    if wdir is not None:
        fpath = os.path.join(wdir, fpath)
    if not os.path.isfile(fpath):
        return None
    with open(fpath, encoding="utf-8") as f:
        return pathspec.PathSpec.from_lines("gitwildmatch", f)


def _ancestor_dir_names(rel_path: str) -> set[str]:
    """Lower-cased names of the ancestor directories of a "/"-separated path."""
    return {p.lower() for p in rel_path.split("/")[:-1]}


def _path_ext(rel_path: str) -> str:
    name = rel_path.rsplit("/", 1)[-1]
    return ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""


def is_figure_path(
    rel_path: str, *, ignore: pathspec.PathSpec | None = None
) -> bool:
    """Whether a repo-relative path looks like an auto-detectable figure."""
    if ignore is not None and ignore.match_file(rel_path):
        return False
    ancestors = _ancestor_dir_names(rel_path)
    ext = _path_ext(rel_path)
    if ext in FIGURE_EXTENSIONS and ancestors & FIGURE_DIRS:
        return True
    # A Plotly figure is stored as JSON; treat .json under a figure-only
    # directory (one that isn't also a data directory) as a figure.
    if ext == ".json" and ancestors & (FIGURE_DIRS - DATA_DIRS):
        return True
    return False


def is_dataset_path(
    rel_path: str, *, ignore: pathspec.PathSpec | None = None
) -> bool:
    """Whether a repo-relative path looks like an auto-detectable dataset."""
    if ignore is not None and ignore.match_file(rel_path):
        return False
    return (
        _path_ext(rel_path) in DATASET_EXTENSIONS
        and bool(_ancestor_dir_names(rel_path) & DATA_DIRS)
        and not is_figure_path(rel_path, ignore=ignore)
    )


def is_result_path(
    rel_path: str, *, ignore: pathspec.PathSpec | None = None
) -> bool:
    """Whether a repo-relative path looks like an auto-detectable result.

    A result is a data-like file (JSON, CSV, etc.) under a ``results``-style
    directory. Anything already detected as a figure or dataset is excluded.
    """
    if ignore is not None and ignore.match_file(rel_path):
        return False
    return (
        _path_ext(rel_path) in RESULT_EXTENSIONS
        and bool(_ancestor_dir_names(rel_path) & RESULT_DIRS)
        and not is_figure_path(rel_path, ignore=ignore)
        and not is_dataset_path(rel_path, ignore=ignore)
    )


def is_presentation_path(
    rel_path: str, *, ignore: pathspec.PathSpec | None = None
) -> bool:
    """Whether a repo-relative path looks like an auto-detectable presentation.

    Either a slide-deck file (PDF/PPTX/KEY) under a ``slides``/``presentations``
    directory, or a file with a presentation-like name (e.g. ``slides.pdf``,
    ``presentation.pdf``) anywhere. Figures are excluded.
    """
    if ignore is not None and ignore.match_file(rel_path):
        return False
    if is_figure_path(rel_path, ignore=ignore):
        return False
    name = rel_path.rsplit("/", 1)[-1].lower()
    if name in PRESENTATION_NAMES:
        return True
    return _path_ext(rel_path) in PRESENTATION_EXTENSIONS and bool(
        _ancestor_dir_names(rel_path) & PRESENTATION_DIRS
    )


PUBLICATION_DIRS = {
    "publication",
    "publications",
    "paper",
    "papers",
    "manuscript",
    "manuscripts",
    "thesis",
    "report",
    "reports",
    "pub",
    "pubs",
}
PUBLICATION_EXTENSIONS = {".pdf", ".tex", ".docx"}
# Files that look like a publication regardless of which directory they live in.
PUBLICATION_NAMES = {
    "paper.pdf",
    "manuscript.pdf",
    "thesis.pdf",
    "report.pdf",
    "paper.tex",
    "main.tex",
    "manuscript.tex",
    "thesis.tex",
}


def is_publication_path(
    rel_path: str, *, ignore: pathspec.PathSpec | None = None
) -> bool:
    """Whether a repo-relative path looks like an auto-detectable publication.

    Either a document (PDF/TeX/DOCX) under a ``paper``/``publication``/
    ``thesis``-style directory, or a file with a publication-like name (e.g.
    ``manuscript.pdf``, ``main.tex``) anywhere. Figures and presentations are
    excluded.
    """
    if ignore is not None and ignore.match_file(rel_path):
        return False
    if is_figure_path(rel_path, ignore=ignore) or is_presentation_path(
        rel_path, ignore=ignore
    ):
        return False
    name = rel_path.rsplit("/", 1)[-1].lower()
    if name in PUBLICATION_NAMES:
        return True
    return _path_ext(rel_path) in PUBLICATION_EXTENSIONS and bool(
        _ancestor_dir_names(rel_path) & PUBLICATION_DIRS
    )


def detect_artifact_kind(
    rel_path: str, *, ignore: pathspec.PathSpec | None = None
) -> str | None:
    """Infer an artifact's release kind from its repo-relative path.

    Returns one of ``"figure"``, ``"presentation"``, ``"publication"``, or
    ``"dataset"``, or ``None`` if the path doesn't look like any of these.
    """
    if is_figure_path(rel_path, ignore=ignore):
        return "figure"
    if is_presentation_path(rel_path, ignore=ignore):
        return "presentation"
    if is_publication_path(rel_path, ignore=ignore):
        return "publication"
    if is_dataset_path(rel_path, ignore=ignore):
        return "dataset"
    return None


def _is_hidden_path(rel_path: str) -> bool:
    return any(part.startswith(".") for part in rel_path.split("/"))


def _is_under_any_dir(rel_path: str, dirs: list[str]) -> bool:
    """Whether ``rel_path`` equals or lives inside any of ``dirs``."""
    return any(rel_path == d or rel_path.startswith(d + "/") for d in dirs)


def _collapse_dataset_folders(paths: list[str]) -> list[str]:
    """Collapse data files into their containing folder.

    A folder holding two or more data files is reported as a single dataset
    rather than file-by-file. Folders nested inside another collapsed folder
    are dropped so only the outermost dataset folder remains.
    """
    by_dir: dict[str, list[str]] = {}
    for p in paths:
        directory = p.rsplit("/", 1)[0] if "/" in p else ""
        by_dir.setdefault(directory, []).append(p)
    collapsed: set[str] = set()
    for directory, group in by_dir.items():
        if directory and len(group) >= 2:
            collapsed.add(directory)
        else:
            collapsed.update(group)
    result = sorted(collapsed)
    return [
        p
        for p in result
        if not any(o != p and p.startswith(o + "/") for o in result)
    ]


def detect_figures(
    candidate_paths: list[str],
    reserved_paths: list[str] | tuple[str, ...] = (),
    ignore: pathspec.PathSpec | None = None,
) -> list[str]:
    """Auto-detected figure paths among ``candidate_paths``.

    Paths under a dot-directory or under one of ``reserved_paths`` (declared
    artifacts and pipeline outputs) are skipped.
    """
    reserved = list(reserved_paths)
    return sorted(
        {
            p
            for p in candidate_paths
            if not _is_hidden_path(p)
            and not _is_under_any_dir(p, reserved)
            and is_figure_path(p, ignore=ignore)
        }
    )


def detect_datasets(
    candidate_paths: list[str],
    reserved_paths: list[str] | tuple[str, ...] = (),
    figure_paths: list[str] | tuple[str, ...] = (),
    ignore: pathspec.PathSpec | None = None,
) -> list[str]:
    """Auto-detected dataset paths among ``candidate_paths``.

    Anything already detected as a figure (``figure_paths``) is excluded, and a
    folder full of data files collapses to a single dataset entry.
    """
    reserved = list(reserved_paths)
    figset = set(figure_paths)
    files = {
        p
        for p in candidate_paths
        if not _is_hidden_path(p)
        and not _is_under_any_dir(p, reserved)
        and p not in figset
        and is_dataset_path(p, ignore=ignore)
    }
    return _collapse_dataset_folders(sorted(files))


def detect_results(
    candidate_paths: list[str],
    reserved_paths: list[str] | tuple[str, ...] = (),
    ignore: pathspec.PathSpec | None = None,
) -> list[str]:
    """Auto-detected result paths among ``candidate_paths``.

    Paths under a dot-directory or under one of ``reserved_paths`` (declared
    artifacts) are skipped.
    """
    reserved = list(reserved_paths)
    return sorted(
        {
            p
            for p in candidate_paths
            if not _is_hidden_path(p)
            and not _is_under_any_dir(p, reserved)
            and is_result_path(p, ignore=ignore)
        }
    )


def is_table_path(
    rel_path: str, *, ignore: pathspec.PathSpec | None = None
) -> bool:
    """Whether a repo-relative path looks like an auto-detectable table.

    Only the extension, since a table is tabular wherever it's kept: the
    same file can be the project's data, its result, and the table a
    reader is shown, and which it is isn't a fact about its directory.
    """
    if ignore is not None and ignore.match_file(rel_path):
        return False
    return _path_ext(rel_path) in TABLE_EXTENSIONS


def detect_tables(
    candidate_paths: list[str],
    reserved_paths: list[str] | tuple[str, ...] = (),
    ignore: pathspec.PathSpec | None = None,
) -> list[str]:
    """Auto-detected table paths among ``candidate_paths``.

    Tables deliberately overlap the other kinds rather than consuming
    them: a detected dataset or result that happens to be tabular is
    listed here as well, so it can be read as a table without being
    declared as one.
    """
    reserved = list(reserved_paths)
    return sorted(
        {
            p
            for p in candidate_paths
            if not _is_hidden_path(p)
            and not _is_under_any_dir(p, reserved)
            and is_table_path(p, ignore=ignore)
        }
    )


def detect_presentations(
    candidate_paths: list[str],
    reserved_paths: list[str] | tuple[str, ...] = (),
    ignore: pathspec.PathSpec | None = None,
) -> list[str]:
    """Auto-detected presentation paths among ``candidate_paths``."""
    reserved = list(reserved_paths)
    return sorted(
        {
            p
            for p in candidate_paths
            if not _is_hidden_path(p)
            and not _is_under_any_dir(p, reserved)
            and is_presentation_path(p, ignore=ignore)
        }
    )


def list_repo_files(wdir: str | None = None) -> list[str]:
    """Repo-relative paths of files Git does not ignore.

    Combines tracked and untracked files while honoring ``.gitignore``, so
    detection skips virtualenvs, ``node_modules``, and other ignored content.
    Paths are returned relative to ``wdir`` (or the current directory), using
    POSIX separators; files outside ``wdir`` are omitted.
    """
    import calkit.git

    try:
        repo = calkit.git.get_repo(wdir)
    except Exception:
        return []
    files = calkit.git.ls_files(
        repo, "--cached", "--others", "--exclude-standard"
    )
    repo_root = repo.working_dir
    base = os.path.abspath(wdir if wdir is not None else ".")
    rel_files = []
    for f in files:
        rel = os.path.relpath(os.path.join(repo_root, f), base)
        if rel.startswith(".."):
            continue
        rel_files.append(Path(rel).as_posix())
    return rel_files


def list_dvc_tracked_files(wdir: str | None = None) -> list[str]:
    """Repo-relative paths of files tracked by DVC.

    DVC-tracked artifacts (added via ``dvc add`` or produced as pipeline
    outputs) are Git-ignored, so they don't appear in :func:`list_repo_files`;
    include them so figures and datasets stored with DVC are still detected.
    Returns an empty list when DVC isn't available or the project isn't a DVC
    repo.
    """
    from calkit.dvc.core import list_paths

    try:
        return [
            p.replace("\\", "/")
            for p in list_paths(wdir=wdir, recursive=True)
            if p
        ]
    except Exception:
        return []


def _reserved_artifact_paths(
    wdir: str | None = None,
    ck_info: dict | None = None,
    kinds: tuple[str, ...] = (
        "figures",
        "datasets",
        "results",
        "presentations",
    ),
) -> list[str]:
    """Paths of artifacts declared in ``calkit.yaml``.

    These are excluded from auto-detection so a declared figure/dataset isn't
    reported twice and individual files inside a declared artifact folder aren't
    listed separately. Pipeline/DVC stage outputs are intentionally *not*
    reserved: a figure or dataset produced by the pipeline should still be
    detected (and shown with its producing stage as provenance).
    """
    import calkit

    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir)
    paths: list[str] = []
    for kind in kinds:
        for obj in ck_info.get(kind) or []:
            if isinstance(obj, dict) and isinstance(obj.get("path"), str):
                paths.append(obj["path"])
    return [p.replace("\\", "/") for p in paths]


def _pipeline_output_paths(
    wdir: str | None = None, ck_info: dict | None = None
) -> list[str]:
    """Pipeline outputs on disk, which are the project's even when neither
    Git nor DVC holds them, e.g., a ``map-paths`` copy.
    """
    import posixpath

    from calkit.pipeline import get_cell_output_paths, get_map_paths_outputs

    stages = ((ck_info or {}).get("pipeline") or {}).get("stages") or {}
    if not isinstance(stages, dict):
        return []
    root = Path(wdir or os.getcwd())
    found: list[str] = []
    for stage in stages.values():
        if not isinstance(stage, dict):
            continue
        stage_wdir = stage.get("wdir") or ""
        outs = [
            posixpath.normpath(posixpath.join(stage_wdir, out))
            for out in (
                out.get("path") if isinstance(out, dict) else out
                for out in stage.get("outputs") or []
            )
            if isinstance(out, str) and out
        ]
        outs += get_map_paths_outputs(stage) + get_cell_output_paths(
            stage, ck_info
        )
        for out in outs:
            full = root / out
            if full.is_file():
                found.append(out)
            elif full.is_dir():
                # E.g., a directory mapping's destination
                for dirpath, _, filenames in os.walk(full):
                    found += [
                        Path(dirpath, f).relative_to(root).as_posix()
                        for f in filenames
                    ]
    return found


def detect_project_artifacts(
    wdir: str | None = None, ck_info: dict | None = None
) -> dict[str, list[str]]:
    """Auto-detect figure and dataset paths in the project at ``wdir``.

    Candidates are the files Git does not ignore, any files tracked by DVC
    (which are Git-ignored), and the pipeline's own outputs on disk. Declared
    artifacts are reserved so they aren't detected again.
    """
    import calkit

    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir)
    ignore = load_detection_ignore(wdir=wdir)
    reserved = _reserved_artifact_paths(wdir=wdir, ck_info=ck_info)
    candidates = list(
        dict.fromkeys(
            [
                *list_repo_files(wdir=wdir),
                *list_dvc_tracked_files(wdir=wdir),
                *_pipeline_output_paths(wdir=wdir, ck_info=ck_info),
            ]
        )
    )
    figures = detect_figures(
        candidates, reserved_paths=reserved, ignore=ignore
    )
    datasets = detect_datasets(
        candidates,
        reserved_paths=reserved,
        figure_paths=figures,
        ignore=ignore,
    )
    results = detect_results(
        candidates, reserved_paths=reserved, ignore=ignore
    )
    presentations = detect_presentations(
        candidates, reserved_paths=reserved, ignore=ignore
    )
    # Tables overlap the other kinds, so only a declared table is reserved
    # from them, and a declared table is still a dataset or result
    tables = detect_tables(
        candidates,
        reserved_paths=_reserved_artifact_paths(
            wdir=wdir, ck_info=ck_info, kinds=("tables",)
        ),
        ignore=ignore,
    )
    return {
        "figures": figures,
        "datasets": datasets,
        "results": results,
        "presentations": presentations,
        "tables": tables,
    }

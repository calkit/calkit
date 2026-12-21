"""Functionality for working with the project's results.

A result is an object-like file---JSON, TOML, or YAML---whose keys are what
gets cited, the way a question's value evidence names one.
"""

from __future__ import annotations

import os
import re
import string
from typing import Any, Literal

# Extensions whose keys can be read, which are the ones a question's
# value evidence can cite
EXTENSIONS = (".json", ".toml", ".yaml", ".yml")
# A format spec for significant figures without exponents, e.g., .2r, as in
# d3-format, which extends Python's specs with it
_FIGURES_SPEC_RE = re.compile(r"^(?P<head>.*?)(?:\.(?P<figures>\d+))?r$")
# A format spec for scientific notation written as math, e.g., .2m, with m,
# for math, a type neither Python nor d3-format uses, taking what e does
# but padding, since math isn't laid out in characters
_MATH_SPEC_RE = re.compile(r"^[-+ ]?z?#?[,_]?(?:\.\d+)?m$")
# Scientific notation as e writes it, which m writes as math
_EXPONENT_RE = re.compile(
    r"(?P<sign>[-+ ]?)(?P<mantissa>\d+(?:\.\d*)?)e(?P<exp>[-+]\d+)"
)
# The math m writes, as LaTeX
_MATH_RE = re.compile(
    r"(?P<sign>[-+]?)(?P<mantissa>[\d.]+) \\times 10\^\{(?P<exp>-?\d+)\}"
)
_SUPERSCRIPTS = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")
# Around the math in text formatted with math_style="marked", control
# characters that text in a document or results file doesn't hold, so the
# math can be told from dollar signs in a template's text
MATH_START = "\x02"
MATH_END = "\x03"
_MARKED_MATH_RE = re.compile(f"{MATH_START}([^{MATH_END}]*){MATH_END}")


def get_unicode_math(tex: str) -> str:
    """The math ``m`` writes, e.g., ``1.23 \\times 10^{-4}``, as Unicode
    text, e.g., ``1.23 × 10⁻⁴``, with a minus sign rather than a hyphen.
    """
    match = _MATH_RE.fullmatch(tex)
    if match is None:
        raise ValueError(f"{tex!r} isn't math a format wrote")
    sign, mantissa, exponent = match.group("sign", "mantissa", "exp")
    return (
        ("\u2212" if sign == "-" else sign)
        + f"{mantissa} × 10"
        + exponent.translate(_SUPERSCRIPTS)
    )


def split_math(text: str) -> list[tuple[str, bool]]:
    """Text formatted with ``math_style="marked"`` as pieces of text, and
    of math, as LaTeX, each with whether it's math.
    """
    parts = _MARKED_MATH_RE.split(text)
    return [(part, i % 2 == 1) for i, part in enumerate(parts) if part]


def format_with_spec(
    value: Any,
    spec: str,
    math_style: Literal["markdown", "unicode", "marked"] = "markdown",
) -> str:
    """Format a value with a Python format spec, with ``r`` for
    significant figures without exponents, e.g., 868.37 as ``870`` with
    ``.2r``, where ``.2g`` would give ``8.7e+02``, or ``m`` for scientific
    notation written as math, e.g., 12345.678 as
    ``$1.23 \\times 10^{4}$`` with ``.2m``, where ``.2e`` would give
    ``1.23e+04``.

    ``r`` rounds half up, the way ``calkit.sty`` does for ``\\ckvalue``,
    and keeps the zeros that are significant, e.g., 1 as ``1.0`` with
    ``.2r``. Anything before the precision, e.g., ``,`` to group
    thousands, means what it does for ``f``, and for ``m``, what it does
    for ``e``.

    Parameters
    ----------
    value : Any
        What to format.
    spec : str
        The format spec, e.g., ``.2f`` or ``,.3r``.
    math_style : {"markdown", "unicode", "marked"}
        How to write ``m``'s math: as LaTeX between dollar signs, as
        Unicode text, e.g., ``1.23 × 10⁴``, for text that isn't read as
        Markdown, or as LaTeX between ``MATH_START`` and ``MATH_END``,
        which ``split_math`` splits text at.

    Returns
    -------
    str
        The formatted value.
    """
    import decimal
    import math
    import numbers

    if spec.endswith("m") and isinstance(value, numbers.Real):
        if not _MATH_SPEC_RE.match(spec):
            raise ValueError(
                f"Can't pad math, as format '{spec}' would; 'm' takes a "
                "sign, a ',' or '_' separator, and a precision"
            )
        text = format(value, spec[:-1] + "e")
        match = _EXPONENT_RE.fullmatch(text)
        # One that isn't finite is as e writes it
        if match is None:
            return text
        sign, mantissa = match.group("sign", "mantissa")
        # A space for a sign is outside the math, which would drop it
        space = " " if sign == " " else ""
        sign = sign.strip()
        tex = f"{sign}{mantissa} \\times 10^{{{int(match.group('exp'))}}}"
        if math_style == "unicode":
            return space + get_unicode_math(tex)
        if math_style == "marked":
            return f"{space}{MATH_START}{tex}{MATH_END}"
        return f"{space}${tex}$"
    match = _FIGURES_SPEC_RE.match(spec)
    if match is None or not isinstance(value, numbers.Real):
        return format(value, spec)
    head = match.group("head")
    figures = max(int(match.group("figures") or 6), 1)
    if isinstance(value, numbers.Integral):
        number = decimal.Decimal(int(value))
    elif math.isfinite(float(value)):
        # Its digits as written to a results file, which calkit.sty rounds
        number = decimal.Decimal(repr(float(value)))
    else:
        return format(float(value), head + "f")
    with decimal.localcontext() as context:
        context.prec = max(context.prec, figures + 1)
        if number:
            exponent = number.adjusted() - figures + 1
            number = number.quantize(
                decimal.Decimal(1).scaleb(exponent), decimal.ROUND_HALF_UP
            )
            # Rounding up to a power of 10, e.g., 9.96 to 10, makes one more
            # figure, which is dropped
            if number.adjusted() - figures + 1 > exponent:
                number = number.quantize(
                    decimal.Decimal(1).scaleb(exponent + 1)
                )
        return format(number, head + "f")


class SpecFormatter(string.Formatter):
    """``str.format`` with ``r`` and ``m`` among the format spec's types, as
    ``format_with_spec`` takes them.
    """

    def __init__(
        self,
        math_style: Literal["markdown", "unicode", "marked"] = "markdown",
    ) -> None:
        self.math_style = math_style

    def format_field(self, value: Any, format_spec: str) -> Any:
        return format_with_spec(value, format_spec, math_style=self.math_style)


def list_results(
    ck_info: dict | None = None,
    wdir: str | None = None,
    declared_only: bool = False,
    status: bool = False,
) -> list[dict]:
    """The project's results, declared and auto-detected.

    Each entry carries its producing stage when the pipeline writes it and,
    with ``status``, whether that stage is up to date, which needs DVC and
    so costs a pipeline status check.
    """
    import calkit.pipeline

    return calkit.pipeline.list_artifacts(
        "results",
        ck_info=ck_info,
        wdir=wdir,
        declared_only=declared_only,
        status=status,
        pending_extensions=EXTENSIONS,
    )


def get_result_values(
    path: str,
    key: str | None = None,
    ck_info: dict | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """A result's values: those calkit.yaml names in its file, under its
    key if it has one, or else every key there, as ``read_result`` reads
    them, up to ``limit``, with how many there are.

    Each item has its ``key``, ``value``, and ``type``, and ``name`` if
    it's named.
    """
    import calkit.entities
    from calkit.questions import resolve_key

    try:
        named = calkit.entities.get_entities(ck_info or {}).get("value", {})
    except ValueError:
        named = {}
    names = {
        v.key: n
        for n, v in named.items()
        if v.path == path
        and v.key
        and (not key or v.key == key or v.key.startswith(key + "."))
    }
    if names:
        data = load_result(path)
        items = []
        for value_key, name in names.items():
            try:
                found = resolve_key(data, value_key)
            except KeyError:
                found = None
            items.append(
                {
                    "name": name,
                    "key": value_key,
                    "value": format_value(found),
                    "type": type(found).__name__,
                }
            )
    else:
        items = read_result(path, keys=[key] if key else None)["items"]
    return {"items": items[:limit], "n_values": len(items)}


def format_value(value: Any) -> str:
    """A value as ``show result`` prints it, with a container on one line
    as JSON."""
    import json

    if isinstance(value, bool) or value is None:
        return json.dumps(value)
    if isinstance(value, (int, float, str)):
        return str(value)
    return json.dumps(value, default=str)


def load_result(path: str, content: bytes | None = None) -> Any:
    """A result file's contents, loaded.

    Parsed by the same reader a question's value evidence uses, so what
    can be shown here and what can be cited are the same thing.
    ``content`` loads the bytes given instead of the file at ``path``,
    which is how a result is read at a Git ref.
    """
    from calkit.questions import parse_evidence_text

    suffix = os.path.splitext(path)[1].lower()
    if suffix not in EXTENSIONS:
        from calkit.detect import TABLE_EXTENSIONS

        # A tabular file is listed as a result too, but its keys are
        # columns, so it's read as a table
        hint = (
            f"; read it with 'calkit show table {path}'"
            if suffix in TABLE_EXTENSIONS
            else "; results are " + ", ".join(EXTENSIONS)
        )
        raise ValueError(f"Can't read a result from a '{suffix}' file" + hint)
    if content is None:
        with open(path, "rb") as f:
            content = f.read()
    return parse_evidence_text(content.decode("utf-8-sig", "replace"), path)


def read_result(
    path: str,
    content: bytes | None = None,
    keys: list[str] | None = None,
    depth: int | None = None,
) -> dict[str, Any]:
    """Read a result as the flat list of keys a citation would name.

    Keys are dotted paths, resolved the way a question's value evidence
    resolves them, so what's printed here is what an answer can cite.
    ``depth`` stops flattening and shows the rest of a value as JSON,
    which keeps a deeply nested file readable.
    """
    from calkit.questions import resolve_key

    def flatten(
        value: Any, depth: int | None = None, prefix: str = ""
    ) -> list[tuple[str, Any]]:
        # A list of scalars is a leaf, since its elements are read
        # together; a list of objects is indexed into
        if depth is not None and depth <= 0:
            return [(prefix, value)]
        if isinstance(value, dict):
            children = [(str(k), v) for k, v in value.items()]
        elif isinstance(value, list) and any(
            isinstance(item, (dict, list)) for item in value
        ):
            children = [(str(i), v) for i, v in enumerate(value)]
        else:
            return [(prefix, value)]
        out: list[tuple[str, Any]] = []
        for key, item in children:
            child = f"{prefix}.{key}" if prefix else key
            out += flatten(item, None if depth is None else depth - 1, child)
        return out

    data = load_result(path, content=content)
    selected: list[tuple[str, Any]] = []
    if keys:
        for key in keys:
            try:
                selected.append((key, resolve_key(data, key)))
            except KeyError:
                raise ValueError(
                    f"No key '{key}' in {path}; it has "
                    + ", ".join(k for k, _ in flatten(data, depth=1))
                ) from None
    else:
        selected.append(("", data))
    items: list[dict] = []
    for prefix, value in selected:
        for key, leaf in flatten(value, depth=depth):
            full = ".".join(p for p in (prefix, key) if p)
            items.append(
                {
                    "key": full or prefix,
                    "value": format_value(leaf),
                    "type": type(leaf).__name__,
                }
            )
    return {"items": items, "n_keys": len(items)}

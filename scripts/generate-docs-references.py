#!/usr/bin/env python3
"""Generate auto-reference docs for CLI, environments, and pipeline stages."""

from __future__ import annotations

import inspect
import re
import types
from collections.abc import Sequence
from enum import Enum
from pathlib import Path
from typing import Any, Union, cast, get_args, get_origin

import typer
from pydantic import BaseModel
from pydantic.fields import PydanticUndefined
from pydantic.json_schema import SkipJsonSchema
from typer.core import TyperArgument, TyperCommand, TyperGroup, TyperOption

from calkit.cli.main.core import app
from calkit.models.base import Model
from calkit.models.environments import Environment
from calkit.models.pipeline import Stage

# Typer's groups aren't commands, though both are documented the same way
CommandObj = TyperCommand | TyperGroup

SYSTEM_LOCK_START = "<!-- AUTO-GENERATED: SYSTEM-LOCK-PROPERTIES:START -->"
SYSTEM_LOCK_END = "<!-- AUTO-GENERATED: SYSTEM-LOCK-PROPERTIES:END -->"
ENV_START = "<!-- AUTO-GENERATED: ENV-KINDS:START -->"
ENV_END = "<!-- AUTO-GENERATED: ENV-KINDS:END -->"
STAGE_START = "<!-- AUTO-GENERATED: PIPELINE-STAGE-KINDS:START -->"
STAGE_END = "<!-- AUTO-GENERATED: PIPELINE-STAGE-KINDS:END -->"
LEGACY_START = "<!-- AUTO-GENERATED: ENV-AND-STAGE-KINDS:START -->"
LEGACY_END = "<!-- AUTO-GENERATED: ENV-AND-STAGE-KINDS:END -->"
KEYS_START = "<!-- AUTO-GENERATED: CALKIT-YAML-KEYS:START -->"
KEYS_END = "<!-- AUTO-GENERATED: CALKIT-YAML-KEYS:END -->"


def rst_to_markdown(text: str) -> str:
    """Convert RST-style inline markup in a docstring to markdown.

    Everything generated here is written back into a file that prettier
    then formats. Emitting markup prettier disagrees with means every
    ``make format`` run reports the generated file as modified, so the
    conversion has to produce what prettier would produce, not merely
    something that renders the same.

    Docstrings are read as Python source as well as rendered as docs, so
    the RST spellings are what belongs in them; normalizing here keeps
    authors from having to write markdown by hand in a docstring.
    """
    # Fenced code is left exactly as written; the split puts each fence
    # at an odd index
    parts = re.split(
        r"(^[ \t]*```.*?^[ \t]*```[ \t]*$)", text, flags=re.M | re.S
    )
    for i in range(0, len(parts), 2):
        # ``double backticks`` are RST inline code; markdown uses one
        part = re.sub(r"(?<!`)``(?!`)", "`", parts[i])
        # *emphasis* is RST (and the natural thing to type); prettier
        # normalizes single-asterisk emphasis to underscores, but leaves
        # **strong** alone. Bounded to one line, and the delimiters
        # exclude '*' and whitespace on both sides so '**strong**' isn't
        # mangled into '_*strong*_' and a '* ' bullet isn't read as an
        # opening delimiter.
        parts[i] = re.sub(
            r"(?<![\w*])\*([^\s*][^*\n]*?[^\s*]|[^\s*])\*(?![\w*])",
            r"_\1_",
            part,
        )
    return "".join(parts)


def make_table(rows: list[tuple[Any, ...]], header: list[str]) -> str:
    if not rows:
        return "(none)\n"

    def _escape_cell(value: str) -> str:
        return value.replace("|", r"\|")

    body = [[str(c) for c in row] for row in rows]
    table = [header, *body]
    col_widths = [
        max(len(_escape_cell(row[col])) for row in table)
        for col in range(len(header))
    ]

    def _format_row(values: list[str]) -> str:
        cells = [
            f" {_escape_cell(values[i]).ljust(col_widths[i])} "
            for i in range(len(values))
        ]
        return "|" + "|".join(cells) + "|"

    sep = "|" + "|".join(f" {'-' * w} " for w in col_widths) + "|"
    out = [_format_row(header), sep]
    for row in body:
        out.append(_format_row(row))
    return "\n".join(out) + "\n"


def _command_text(cmd: CommandObj) -> str:
    # CLI helps are written in RST style; convert so prettier doesn't
    # rewrite the generated file and fail the pre-commit hook.
    text = (cmd.help or cmd.short_help or "").strip()
    return rst_to_markdown(text)


def _command_desc(cmd: CommandObj) -> str:
    text = _command_text(cmd)
    if not text:
        return ""
    first_para = re.split(r"\n\s*\n", text, maxsplit=1)[0]
    first_para = " ".join(first_para.split())
    m = re.match(r"^(.+?[.!?])(?:\s|$)", first_para)
    return m.group(1) if m else first_para


def _command_desc_full(cmd: CommandObj) -> str:
    text = _command_text(cmd)
    if not text:
        return ""
    paragraphs = [
        " ".join(para.split())
        for para in re.split(r"\n\s*\n", text)
        if para.strip()
    ]
    return "\n\n".join(paragraphs)


def _list_commands(group: TyperGroup) -> list[tuple[str, CommandObj]]:
    return [
        (name, cast(CommandObj, cmd))
        for name, cmd in group.commands.items()
        if not getattr(cmd, "hidden", False)
    ]


def _list_unique_commands(
    group: TyperGroup,
) -> list[tuple[list[str], CommandObj]]:
    alias_re = re.compile(r"\balias for ['\"]([^'\"]+)['\"]", re.IGNORECASE)
    commands: list[tuple[list[str], CommandObj]] = []
    for name, cmd in _list_commands(group):
        desc = _command_text(cmd)
        if alias_re.search(desc):
            continue
        commands.append(([name], cmd))
    return commands


def _type_name(param: TyperOption | TyperArgument, cmd_obj: CommandObj) -> str:
    # Without the values, the table would leave the reader to guess them
    choices = param.type_descriptor.choices
    if choices is not None:
        values = [c.value if isinstance(c, Enum) else c for c in choices]
        return "choice(" + ", ".join(str(v) for v in values) + ")"
    name = param.display_type(typer.Context(cmd_obj)).strip("<>")
    return "boolean" if name == "bool" else name


def _default_value(param: TyperOption | TyperArgument) -> str:
    default = getattr(param, "default", None)
    if default is None:
        return ""
    if callable(default):
        return "<dynamic>"
    if isinstance(default, (list, tuple)):
        return ", ".join(_scalar_default(v) for v in default)
    return _scalar_default(default)


def _scalar_default(value: object) -> str:
    # An option whose type is an Enum has an Enum member as its default,
    # whose str() is 'ClassName.member'. What the user types is the value,
    # which is also what the choices in the same row are written as.
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


def _param_help(param: TyperOption | TyperArgument) -> str:
    help_text = getattr(param, "help", "") or ""
    return " ".join(help_text.split())


def _usage(command_path: str, cmd_obj: CommandObj) -> str:
    parts = [command_path]

    has_visible_options = any(
        isinstance(param, TyperOption) and not getattr(param, "hidden", False)
        for param in cmd_obj.params
    )
    if has_visible_options:
        parts.append("[OPTIONS]")

    for param in cmd_obj.params:
        if not isinstance(param, TyperArgument):
            continue
        arg_name = (param.name or "arg").upper().replace("_", "-")
        if param.nargs != 1:
            arg_name += "..."
        if not param.required:
            arg_name = f"[{arg_name}]"
        parts.append(arg_name)

    if isinstance(cmd_obj, TyperGroup) and cmd_obj.commands:
        parts.extend(["COMMAND", "[ARGS]..."])

    return " ".join(parts)


def _args_table(cmd_obj: CommandObj) -> str:
    rows: list[list[str]] = []
    for param in cmd_obj.params:
        if not isinstance(param, TyperArgument):
            continue
        name = f"`{param.name}`"
        ptype = _type_name(param, cmd_obj)
        required = "yes" if param.required else "no"
        default = _default_value(param)
        help_txt = _param_help(param)
        rows.append([name, ptype, required, default, help_txt])
    return (
        make_table(
            [tuple(r) for r in rows],
            ["Argument", "Type", "Required", "Default", "Description"],
        )
        if rows
        else "(none)\n"
    )


def _has_args(cmd_obj: CommandObj) -> bool:
    return any(isinstance(param, TyperArgument) for param in cmd_obj.params)


def _opts_table(cmd_obj: CommandObj) -> str:
    rows: list[list[str]] = []
    for param in cmd_obj.params:
        if not isinstance(param, TyperOption):
            continue
        if getattr(param, "hidden", False):
            continue
        option_names = [*param.opts, *param.secondary_opts]
        options = ", ".join(f"`{opt}`" for opt in option_names)
        ptype = _type_name(param, cmd_obj)
        required = "yes" if param.required else "no"
        default = _default_value(param)
        help_txt = _param_help(param)
        rows.append([options, ptype, required, default, help_txt])
    return (
        make_table(
            [tuple(r) for r in rows],
            ["Option", "Type", "Required", "Default", "Description"],
        )
        if rows
        else "(none)\n"
    )


def _has_visible_options(cmd_obj: CommandObj) -> bool:
    for param in cmd_obj.params:
        if not isinstance(param, TyperOption):
            continue
        if getattr(param, "hidden", False):
            continue
        option_names = [*param.opts, *param.secondary_opts]
        if set(option_names) <= {"--help", "-h"}:
            continue
        return True
    return False


def _append_command_details(
    lines: list[str],
    command_path: str,
    cmd_obj: CommandObj,
    heading: str = "###",
    anchor: str | None = None,
) -> None:
    if anchor:
        lines.append(f'<a id="{anchor}"></a>')
        lines.append("")
    lines.append(f"{heading} `{command_path}`")
    lines.append("")
    cmd_desc = _command_desc_full(cmd_obj)
    if cmd_desc:
        lines.append(cmd_desc)
        lines.append("")
    lines.append("Usage:")
    lines.append("")
    lines.append("```text")
    lines.append(_usage(command_path, cmd_obj))
    lines.append("```")
    lines.append("")
    if _has_args(cmd_obj):
        lines.append("Arguments:")
        lines.append("")
        lines.append(_args_table(cmd_obj).rstrip())
        lines.append("")
    if _has_visible_options(cmd_obj):
        lines.append("Options:")
        lines.append("")
        lines.append(_opts_table(cmd_obj).rstrip())
        lines.append("")


def _command_label(names: list[str]) -> str:
    return f"`{names[0]}`"


def _command_path_label(prefix: str, names: list[str]) -> str:
    return f"{prefix} {names[0]}"


def _slug(text: str) -> str:
    lowered = text.lower()
    cleaned = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    return cleaned or "command"


def _top_command_anchor(names: list[str]) -> str:
    return "top-command-" + _slug(names[0])


def _group_anchor(names: list[str]) -> str:
    return "command-group-" + _slug(names[0])


def _command_link_label(names: list[str], anchor: str) -> str:
    return f"[{_command_label(names)}](#{anchor})"


def generate_cli_markdown() -> str:
    root_cmd = typer.main.get_command(app)
    if not isinstance(root_cmd, TyperGroup):
        raise TypeError("Expected root CLI command to be a Typer group")

    def _append_subcommands(
        path: str, anchor: str, group: TyperGroup, level: int
    ) -> None:
        # Recurses into nested groups, e.g., `calkit hub link`
        subcommands = _list_unique_commands(group)
        lines.append(
            make_table(
                [
                    (
                        _command_link_label(
                            names, f"{anchor}-{_slug(names[0])}"
                        ),
                        _command_desc(sub_cmd),
                    )
                    for names, sub_cmd in subcommands
                ],
                ["Command", "Description"],
            ).rstrip()
        )
        lines.append("")
        for sub_names, sub_obj in subcommands:
            sub_path = _command_path_label(path, sub_names)
            sub_anchor = f"{anchor}-{_slug(sub_names[0])}"
            _append_command_details(
                lines,
                sub_path,
                sub_obj,
                heading="#" * level,
                anchor=sub_anchor,
            )
            if isinstance(sub_obj, TyperGroup) and sub_obj.commands:
                _append_subcommands(sub_path, sub_anchor, sub_obj, level + 1)

    top_summary = _command_desc(root_cmd)
    top_commands = [
        (names, cmd_obj, _command_desc(cmd_obj))
        for names, cmd_obj in _list_unique_commands(root_cmd)
    ]
    lines: list[str] = []
    lines.append("# CLI reference")
    lines.append("")
    lines.append("<!-- prettier-ignore -->")
    lines.append("!!! note")
    lines.append(
        "    `ck` is an abbreviated alias for the `calkit` executable."
    )
    lines.append(
        '    All `calkit` commands can be run as `ck` instead, e.g., `ck save -am "..."`.'
    )
    lines.append("")
    if top_summary:
        lines.append(top_summary)
        lines.append("")
    lines.append("## Top-level commands")
    lines.append("")

    def _top_table_anchor(names: list[str], cmd_obj: CommandObj) -> str:
        is_group_with_subcommands = isinstance(cmd_obj, TyperGroup) and bool(
            cmd_obj.commands
        )
        return (
            _group_anchor(names)
            if is_group_with_subcommands
            else _top_command_anchor(names)
        )

    lines.append(
        make_table(
            [
                (
                    _command_link_label(
                        names, _top_table_anchor(names, cmd_obj)
                    ),
                    desc,
                )
                for names, cmd_obj, desc in top_commands
            ],
            ["Command", "Description"],
        ).rstrip()
    )
    lines.append("")
    lines.append("## Top-level command details")
    lines.append("")
    for cmd_names, cmd_obj, _ in top_commands:
        if isinstance(cmd_obj, TyperGroup) and cmd_obj.commands:
            continue
        _append_command_details(
            lines,
            _command_path_label("calkit", cmd_names),
            cmd_obj,
            heading="###",
            anchor=_top_command_anchor(cmd_names),
        )
    lines.append("## Command groups")
    lines.append("")
    found_group = False
    for cmd_names, cmd_obj, cmd_desc in top_commands:
        if not isinstance(cmd_obj, TyperGroup):
            continue
        subcommands = _list_unique_commands(cmd_obj)
        if not subcommands:
            continue
        found_group = True
        lines.append(f'<a id="{_group_anchor(cmd_names)}"></a>')
        lines.append("")
        lines.append(f"### `{_command_path_label('calkit', cmd_names)}`")
        lines.append("")
        if cmd_desc:
            lines.append(cmd_desc)
            lines.append("")
        _append_subcommands(
            _command_path_label("calkit", cmd_names),
            "subcommand-" + _slug(cmd_names[0]),
            cmd_obj,
            4,
        )
    if not found_group:
        lines.append("No command groups were detected.")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _is_internal(annotation: Any) -> bool:
    """Whether a type is left out of the schema, so isn't one to write."""
    return any(
        isinstance(m, SkipJsonSchema)
        for m in getattr(annotation, "__metadata__", ())
    )


def _annotation_to_text(annotation: Any) -> str:
    # Unwrap Annotated first, else pydantic's metadata (e.g. the repr of a
    # Discriminator) leaks into the table. Checked via __metadata__ rather
    # than the origin, which stringifies as "<class 'typing.Annotated'>".
    if hasattr(annotation, "__metadata__"):
        return _annotation_to_text(annotation.__origin__)
    origin = get_origin(annotation)
    if origin is None:
        if annotation is type(None):
            return "None"
        if hasattr(annotation, "__name__"):
            return str(annotation.__name__)
        return str(annotation).replace("typing.", "")
    args = get_args(annotation)
    if origin is list:
        return f"list[{_annotation_to_text(args[0]) if args else 'Any'}]"
    if origin is dict:
        k = _annotation_to_text(args[0]) if len(args) > 0 else "Any"
        v = _annotation_to_text(args[1]) if len(args) > 1 else "Any"
        return f"dict[{k}, {v}]"
    if str(origin).endswith("Literal"):
        return "Literal[" + ", ".join(repr(a) for a in args) + "]"
    if str(origin).endswith("Union") or origin is types.UnionType:
        return " | ".join(
            _annotation_to_text(a) for a in args if not _is_internal(a)
        )
    txt = str(annotation).replace("typing.", "")
    txt = re.sub(r" at 0x[0-9a-fA-F]+", "", txt)
    return txt


def _default_to_text(default: Any) -> str:
    if default is PydanticUndefined:
        return ""
    if default is None:
        return "null"
    if default == "":
        return '""'
    if isinstance(default, str):
        return repr(default).replace("_", r"\_")
    if isinstance(default, (list, dict, tuple)):
        return ""
    return repr(default)


def _description_to_text(field: Any) -> str:
    """Render a field's description as a single-line table cell."""
    description = getattr(field, "description", None)
    if not description:
        return ""
    return " ".join(description.split())


def _is_required(field: Any) -> bool:
    is_required = getattr(field, "is_required", None)
    if callable(is_required):
        return bool(is_required())
    return field.default is PydanticUndefined


def _docstring_text(obj: Any) -> str:
    doc = getattr(obj, "__doc__", None)
    if not doc:
        return ""
    # cleandoc removes the uniform indentation Python docstrings carry while
    # keeping any relative indentation, which markdown needs for things like
    # wrapped list items
    lines = inspect.cleandoc(doc).splitlines()
    cleaned: list[str] = []
    prev_blank = False
    for line in lines:
        if not line:
            if prev_blank:
                continue
            cleaned.append("")
            prev_blank = True
            continue
        cleaned.append(line)
        prev_blank = False
    text = "\n".join(cleaned).strip()
    return rst_to_markdown(text)


def _kind_for_model_class(cls: type[Any]) -> str:
    fields = getattr(cls, "model_fields", {})
    kind_field = fields.get("kind")
    if kind_field is None:
        return ""
    if kind_field.default is not PydanticUndefined:
        return str(kind_field.default)
    ann = kind_field.annotation
    origin = get_origin(ann)
    if str(origin).endswith("Literal"):
        args = get_args(ann)
        if len(args) == 1:
            return str(args[0])
    return ""


def _class_doc_lines(cls: type[Any] | None) -> list[str]:
    if cls is None:
        return ["Model class: _(not available)_", ""]
    lines = [f"Model class: `{cls.__name__}`", ""]
    docstring = _docstring_text(cls)
    if docstring:
        lines.append(docstring)
        lines.append("")
    return lines


# A union of more than this many model types is summarized by the base class
# they share, if any. Spelling out all thirteen environment kinds makes a
# table column unreadable and says less than the name of the concept does.
_MAX_UNION_MEMBERS = 4


def _shared_model_base(types_: list[Any]) -> type[BaseModel] | None:
    """Return the model base every one of ``types_`` derives from, if any.

    ``BaseModel`` itself doesn't count, nor Calkit's ``Model``: they're
    shared by everything, so would summarize a union as nothing at all.
    """
    if not all(
        isinstance(t, type) and issubclass(t, BaseModel) for t in types_
    ):
        return None
    # Walk the first member's bases from most to least specific, so the
    # narrowest shared base wins
    for base in types_[0].__mro__[1:]:
        if base in (BaseModel, Model):
            break
        if all(issubclass(t, base) for t in types_):
            return cast(type[BaseModel], base)
    return None


def _render_field_type(ann: Any) -> str:
    """Render a Pydantic field annotation as it should appear in the docs.

    Optionality is conveyed by the separate "Required" column, so ``X | None``
    is rendered as ``X``.
    """
    # Unwrap Annotated, else pydantic's metadata (e.g. Discriminator(...))
    # leaks into the docs as the repr of an internal object
    if hasattr(ann, "__metadata__"):
        return _render_field_type(ann.__origin__)
    origin = get_origin(ann)
    if origin is Union or isinstance(ann, types.UnionType):
        non_none = [
            a
            for a in get_args(ann)
            if a is not type(None) and not _is_internal(a)
        ]
        if len(non_none) == 1:
            return _render_field_type(non_none[0])
        if len(non_none) > _MAX_UNION_MEMBERS:
            shared = _shared_model_base(non_none)
            if shared is not None:
                return shared.__name__
        return " | ".join(_render_field_type(a) for a in non_none)
    if origin is not None and str(origin).endswith("Literal"):
        return "Literal[" + "|".join(repr(v) for v in get_args(ann)) + "]"
    if origin in (list, set, tuple):
        inner = ", ".join(_render_field_type(a) for a in get_args(ann))
        return f"{origin.__name__}[{inner}]"
    if origin is dict:
        key_t, val_t = get_args(ann)
        return (
            f"dict[{_render_field_type(key_t)}, {_render_field_type(val_t)}]"
        )
    if isinstance(ann, type):
        return ann.__name__
    return str(ann)


# Fields declared on the Environment base; we list them after the
# kind-specific ones so each table leads with the fields that matter most.
_ENV_META_FIELDS = ("description",)


def _env_rows_from_model(cls: type[Any]) -> list[tuple[str, ...]]:
    """Derive doc table rows directly from a Pydantic environment model."""
    fields = cls.model_fields
    kind_specific = [
        name for name in fields if name not in ("kind",) + _ENV_META_FIELDS
    ]
    meta = [name for name in _ENV_META_FIELDS if name in fields]
    ordered = (["kind"] if "kind" in fields else []) + kind_specific + meta
    rows: list[tuple[str, ...]] = []
    for name in ordered:
        field = fields[name]
        # ``kind`` carries a default for convenience but is always required in
        # a definition, so it's the one field we don't infer from the default.
        required = name == "kind" or field.is_required()
        # Use the alias when there is one, since that's the key actually
        # written in calkit.yaml
        param = field.alias or name
        rows.append(
            (
                param,
                _render_field_type(field.annotation),
                "required" if required else "optional",
                # Subclasses narrow ``kind`` without restating what it means,
                # so fall back to the base environment's description
                _description_to_text(field)
                or _description_to_text(Environment.model_fields.get(name)),
            )
        )
    return rows


def generate_environment_kinds_markdown() -> str:
    def get_subclasses(cls: type) -> list[type]:
        # Including those of a base like ComposableEnvironment
        return [
            s for c in cls.__subclasses__() for s in [c, *get_subclasses(c)]
        ]

    # Derived from the models rather than listed by hand, the same way the
    # stage kinds are. A hand-kept list is a list that silently omits a
    # kind -- 'pbs' was missing from the reference entirely for exactly
    # that reason.
    env_classes = [Environment] + sorted(
        (
            cls
            for cls in get_subclasses(Environment)
            if _kind_for_model_class(cls)
        ),
        key=_kind_for_model_class,
    )
    env_classes_by_kind = {
        _kind_for_model_class(cls): cls
        for cls in env_classes
        if _kind_for_model_class(cls)
    }

    env_kinds: dict[str, list[tuple[str, ...]]] = {
        kind: _env_rows_from_model(cls)
        for kind, cls in env_classes_by_kind.items()
    }
    lines = [
        "### Environment kind reference",
        "",
        "Environment definitions belong in the `environments` section of `calkit.yaml`.",
        "",
    ]
    for kind, rows in env_kinds.items():
        lines.append(f"#### `{kind}`")
        lines.append("")
        lines.extend(_class_doc_lines(env_classes_by_kind.get(kind)))
        normalized_rows = [
            (
                param,
                typ,
                "yes" if requirement.strip().lower() == "required" else "no",
                description,
            )
            for param, typ, requirement, description in rows
        ]
        lines.append(
            make_table(
                normalized_rows,
                ["Parameter", "Type", "Required", "Description"],
            ).rstrip()
        )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _models_in_annotation(annotation: Any) -> list[type[BaseModel]]:
    """Find the Pydantic models a field annotation refers to.

    Containers, unions, and ``Annotated`` are all unwrapped, so
    ``list[str | PathOutput] | None`` yields ``PathOutput``.
    """
    found: list[type[BaseModel]] = []
    if _is_internal(annotation):
        return found
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        found.append(annotation)
    for arg in get_args(annotation):
        found.extend(_models_in_annotation(arg))
    return found


def _collect_nested_models(
    classes: Sequence[type[BaseModel]],
    exclude: Sequence[type[BaseModel]] = (),
) -> list[type[BaseModel]]:
    """Walk out from some models to every model reachable from their fields.

    Breadth-first, so the models named directly in the parameter tables come
    before the ones only reachable through them. Excluding a model also stops
    the walk there, which is how a key documented on its own page keeps its
    whole subtree off this table.
    """
    queue = [
        model
        for cls in classes
        for field in cls.model_fields.values()
        for model in _models_in_annotation(field.annotation)
    ]
    ordered: list[type[BaseModel]] = []
    seen = set(classes) | set(exclude)
    while queue:
        cls = queue.pop(0)
        if cls in seen:
            continue
        seen.add(cls)
        ordered.append(cls)
        for field in cls.model_fields.values():
            queue.extend(_models_in_annotation(field.annotation))
    return ordered


def _nested_type_markdown(
    classes: Sequence[type[BaseModel]],
    title: str = "Nested parameter types",
    intro: str = (
        "Some parameters above take objects rather than plain values. The "
        "properties of each are described below."
    ),
    exclude: Sequence[type[BaseModel]] = (),
) -> list[str]:
    """Document the models that the tables above are built out of.

    Those tables can only name a type like ``PathOutput``; this is where a
    reader finds out what actually goes inside one.
    """
    lines = [
        f"### {title}",
        "",
        intro,
        "",
    ]
    for cls in _collect_nested_models(classes, exclude=exclude):
        lines.append(f"#### `{cls.__name__}`")
        lines.append("")
        docstring = _docstring_text(cls)
        if docstring:
            lines.append(docstring)
            lines.append("")
        rows = [
            (
                f"`{field.alias or name}`",
                _annotation_to_text(field.annotation),
                "yes" if _is_required(field) else "no",
                _default_to_text(field.default),
                _description_to_text(field),
            )
            for name, field in cls.model_fields.items()
        ]
        lines.append(
            make_table(
                rows,
                ["Parameter", "Type", "Required", "Default", "Description"],
            ).rstrip()
        )
        lines.append("")
    return lines


def generate_stage_kinds_markdown() -> str:
    def get_subclasses(cls: type) -> list[type]:
        # Including those of a base like MatlabStage
        return [
            s for c in cls.__subclasses__() for s in [c, *get_subclasses(c)]
        ]

    base_fields = Stage.model_fields
    # Kinds Calkit generates rather than anyone writing them are left out
    stage_classes = [
        cls
        for cls in get_subclasses(Stage)
        if _kind_for_model_class(cls) and not getattr(cls, "internal", False)
    ]
    stage_classes = sorted(stage_classes, key=_kind_for_model_class)

    lines = [
        "## Pipeline stage kind reference",
        "",
        "Stage definitions belong in `pipeline.stages` in `calkit.yaml`.",
        "",
        "Common stage parameters:",
        "",
    ]

    common_rows: list[tuple[str, ...]] = []
    for name, field in base_fields.items():
        if name in {"kind", "name"}:
            continue
        common_rows.append(
            (
                f"`{name}`",
                _annotation_to_text(field.annotation),
                "yes" if _is_required(field) else "no",
                _default_to_text(field.default),
                _description_to_text(field),
            )
        )
    lines.append(
        make_table(
            common_rows,
            ["Parameter", "Type", "Required", "Default", "Description"],
        ).rstrip()
    )
    lines.append("")
    lines.append(
        "Parameters whose type is a named object, like `PathOutput`, are "
        "described under "
        "[nested parameter types](#nested-parameter-types)."
    )
    lines.append("")

    for cls in stage_classes:
        kind = _kind_for_model_class(cls)
        lines.append(f"### `{kind}`")
        lines.append("")
        lines.extend(_class_doc_lines(cls))
        extra_rows: list[tuple[str, ...]] = []
        for name, field in cls.model_fields.items():
            if name == "kind":
                continue
            base_field = base_fields.get(name)
            is_new = base_field is None
            changed_default = (
                base_field is not None and base_field.default != field.default
            )
            changed_type = (
                base_field is not None
                and base_field.annotation != field.annotation
            )
            if not (is_new or changed_default or changed_type):
                continue
            extra_rows.append(
                (
                    f"`{name}`",
                    _annotation_to_text(field.annotation),
                    "yes" if _is_required(field) else "no",
                    _default_to_text(field.default),
                    # A subclass that overrides a field only to change its
                    # default doesn't restate the description, so fall back to
                    # the base stage's
                    _description_to_text(field)
                    or _description_to_text(base_field),
                )
            )
        if extra_rows:
            lines.append(
                make_table(
                    extra_rows,
                    [
                        "Kind-specific parameter",
                        "Type",
                        "Required",
                        "Default",
                        "Description",
                    ],
                ).rstrip()
            )
        else:
            lines.append("No additional kind-specific parameters.")
        lines.append("")
    lines.extend(_nested_type_markdown([Stage] + stage_classes))
    return "\n".join(lines).rstrip() + "\n"


# Keys whose contents are big enough to have earned their own page, which
# says far more than a type name in a table can
_KEY_DOC_PAGES = {
    "requirements": "requirements.md",
    "dependencies": "requirements.md",
    "environments": "environments.md",
    "pipeline": "pipeline/index.md",
    "questions": "questions.md",
    "datasets": "datasets.md",
    "references": "references.md",
    "procedures": "tutorials/procedures.md",
    "releases": "releases.md",
}


def generate_top_level_keys_markdown() -> str:
    """Document the top-level keys of calkit.yaml, from ``ProjectInfo``."""
    from calkit.models.core import ProjectInfo

    rows: list[tuple[str, ...]] = []
    for name, field in ProjectInfo.model_fields.items():
        key = field.alias or name
        page = _KEY_DOC_PAGES.get(name)
        rows.append(
            (
                f"[`{key}`]({page})" if page else f"`{key}`",
                _render_field_type(field.annotation),
                "yes" if _is_required(field) else "no",
                _description_to_text(field),
            )
        )
    lines = [
        make_table(rows, ["Key", "Type", "Required", "Description"]).rstrip(),
        "",
    ]
    # A key with its own page is described there, so neither it nor anything
    # underneath it belongs in the table below
    documented_elsewhere = [
        model
        for name, field in ProjectInfo.model_fields.items()
        if name in _KEY_DOC_PAGES
        for model in _models_in_annotation(field.annotation)
    ]
    lines.extend(
        _nested_type_markdown(
            [ProjectInfo],
            title="Nested types",
            intro=(
                "Keys above whose type is a named object, like `Figure`, "
                "hold the properties described below."
            ),
            exclude=documented_elsewhere,
        )
    )
    return "\n".join(lines).rstrip() + "\n"


def _replace_marked_block(
    content: str,
    start_marker: str,
    end_marker: str,
    block: str,
) -> str:
    replacement = f"{start_marker}\n\n{block.rstrip()}\n\n{end_marker}"
    if start_marker in content and end_marker in content:
        start = content.index(start_marker)
        end = content.index(end_marker) + len(end_marker)
        return content[:start] + replacement + content[end:]
    return content.rstrip() + "\n\n" + replacement + "\n"


def _remove_legacy_combined_block(content: str) -> str:
    if LEGACY_START in content and LEGACY_END in content:
        start = content.index(LEGACY_START)
        end = content.index(LEGACY_END) + len(LEGACY_END)
        content = content[:start].rstrip() + "\n\n" + content[end:].lstrip()
    return content


def generate_system_lock_properties_markdown() -> str:
    """Table of the machine properties a ``system`` environment can lock."""
    from calkit.environments import (
        SYSTEM_LOCK_PROPERTIES,
        SYSTEM_LOCK_PROPERTY_DESCRIPTIONS,
        SYSTEM_LOCK_PROPERTY_PLATFORMS,
    )

    rows = []
    for prop in SYSTEM_LOCK_PROPERTIES:
        description = SYSTEM_LOCK_PROPERTY_DESCRIPTIONS.get(prop, "")
        only_on = SYSTEM_LOCK_PROPERTY_PLATFORMS.get(prop)
        if only_on:
            # platform.system() names, spelled the way people say them
            friendly = {"Darwin": "macOS"}.get(only_on, only_on)
            description = f"{description} {friendly} only.".strip()
        rows.append((f"`{prop}`", description))
    # No leading newline: _replace_marked_block already separates the block
    # from its markers, and an extra blank line here is one Prettier strips
    # right back out -- leaving the generator and the formatter undoing each
    # other on every commit.
    return (
        "The properties that can be locked are:\n\n"
        + make_table(rows, ["Property", "Description"]).rstrip()
        + "\n\nAny app's version can be locked too, as `<app>-version`, "
        "e.g., `gcc-version`.\n"
        "A version is recorded as its number up to the patch part,\n"
        "e.g., `27.3.1` from `Docker version 27.3.1, build ce12230`,\n"
        "or `6.8.0` from a Linux kernel release `6.8.0-45-generic`.\n"
        "Any version can end in `-major` or `-minor` to lock only those "
        "parts,\n"
        "e.g., `python-version-minor` records `3.12` for Python 3.12.8,\n"
        "so only a move to another minor version counts as a change.\n"
        "`-patch` is the same as no ending, and `-full` keeps a suffix "
        "attached to\n"
        "the number, e.g., `11.4.0-1ubuntu1~22.04` for Ubuntu's GCC "
        "11.4.0.\n"
        "\nRun `calkit describe system` to see what these are on the "
        "machine you're on.\n"
    )


def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent

    cli_doc = repo_root / "docs" / "cli-reference.md"
    cli_doc.write_text(generate_cli_markdown(), encoding="utf-8", newline="\n")

    env_doc = repo_root / "docs" / "environments.md"
    env_content = _remove_legacy_combined_block(
        env_doc.read_text(encoding="utf-8")
    )
    env_content = _replace_marked_block(
        env_content,
        ENV_START,
        ENV_END,
        generate_environment_kinds_markdown(),
    )
    env_content = _replace_marked_block(
        env_content,
        SYSTEM_LOCK_START,
        SYSTEM_LOCK_END,
        generate_system_lock_properties_markdown(),
    )
    env_doc.write_text(env_content, encoding="utf-8", newline="\n")

    pipeline_doc = repo_root / "docs" / "pipeline" / "index.md"
    pipeline_content = _replace_marked_block(
        pipeline_doc.read_text(encoding="utf-8"),
        STAGE_START,
        STAGE_END,
        generate_stage_kinds_markdown(),
    )
    pipeline_doc.write_text(pipeline_content, encoding="utf-8", newline="\n")

    keys_doc = repo_root / "docs" / "calkit-yaml.md"
    keys_content = _replace_marked_block(
        keys_doc.read_text(encoding="utf-8"),
        KEYS_START,
        KEYS_END,
        generate_top_level_keys_markdown(),
    )
    keys_doc.write_text(keys_content, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()

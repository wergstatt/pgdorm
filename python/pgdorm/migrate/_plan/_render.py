"""Human-reviewable multi-line Python renderer for generated `pgdm.Migration` files."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import fields
from enum import StrEnum

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ColumnSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    GrantSnapshot,
    IndexSnapshot,
    PolicySnapshot,
    RoleSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._plan._ops import MigrationOp, RunPython
from pgdorm.migrate._plan._ops_lifecycle import PartitionSpec
from pgdorm.migrate._plan._version import _NON_ALNUM_RE

_MAX_WIDTH = 88
_UNESCAPE_SINGLE_QUOTE_RE = re.compile(r"(\\\\)|\\'")

_SNAPSHOT_TYPES = (
    TableSnapshot,
    ColumnSnapshot,
    TemporalSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    CheckSnapshot,
    UniqueSnapshot,
    IndexSnapshot,
    PolicySnapshot,
    RoleSnapshot,
    GrantSnapshot,
)


def _py_str(text: str) -> str:
    """Format a Python string literal with double quotes matching Ruff/Black conventions."""
    raw = repr(text)
    if raw[0] == "'":
        if '"' not in text:
            inner = _UNESCAPE_SINGLE_QUOTE_RE.sub(lambda m: m.group(1) or "'", raw[1:-1])
            return f'"{inner}"'
        if "'" in text and text.count('"') <= text.count("'"):
            inner = _UNESCAPE_SINGLE_QUOTE_RE.sub(lambda m: m.group(1) or "'", raw[1:-1])
            return f'"{inner.replace(chr(34), chr(92) + chr(34))}"'
    return raw


def _format_inline_scalar(val: object) -> str | None:
    if isinstance(val, str) and not isinstance(val, StrEnum):
        return _py_str(val)
    if isinstance(val, StrEnum):
        return f"pgdm.enums.{type(val).__name__}.{val.name}"
    if isinstance(val, (bool, int, float)) or val is None:
        return repr(val)
    return None


def _try_inline_mapping[K, V](data: Mapping[K, V], indent: int) -> str | None:
    if len(data) > 3:
        return None
    items: list[str] = []
    for k, v in data.items():
        if isinstance(v, (Mapping, list, tuple)) and v:
            return None
        k_s = _format_value(k, indent + 4)
        v_s = _format_value(v, indent + 4)
        items.append(f"{k_s}: {v_s}")
    inline = "{" + ", ".join(items) + "}"
    return inline if indent + len(inline) <= _MAX_WIDTH else None


def _format_mapping[K, V](data: Mapping[K, V], indent: int) -> str:
    if (inline := _try_inline_mapping(data, indent)) is not None:
        return inline
    pad = " " * (indent + 4)
    end_pad = " " * indent
    lines = ["{"]
    for k, v in data.items():
        k_s = _format_value(k, indent + 4)
        v_s = _format_value(v, indent + 4)
        lines.append(f"{pad}{k_s}: {v_s},")
    lines.append(f"{end_pad}}}")
    return "\n".join(lines)


def _format_sequence(seq: Sequence[object], indent: int, *, open_ch: str, close_ch: str) -> str:
    if not seq:
        return f"{open_ch}{close_ch}"
    is_tuple = open_ch == "("
    rendered = [_format_value(item, indent + 4) for item in seq]
    force_multiline = any(
        isinstance(item, (Mapping, PartitionSpec, *_SNAPSHOT_TYPES)) for item in seq
    )
    if not force_multiline and all("\n" not in s for s in rendered):
        suffix = "," if is_tuple and len(rendered) == 1 else ""
        inline = f"{open_ch}{', '.join(rendered)}{suffix}{close_ch}"
        if indent + len(inline) <= _MAX_WIDTH:
            return inline
    pad = " " * (indent + 4)
    end_pad = " " * indent
    lines = [open_ch]
    for s in rendered:
        lines.append(f"{pad}{s},")
    lines.append(f"{end_pad}{close_ch}")
    return "\n".join(lines)


def _format_partition_spec(spec: PartitionSpec, indent: int) -> str:
    parts = [f"name={_py_str(spec.name)}"]
    if spec.for_values is not None:
        parts.append(f"for_values={_py_str(spec.for_values)}")
    if spec.is_default:
        parts.append("is_default=True")
    inline = f"pgdm.PartitionSpec({', '.join(parts)})"
    if indent + len(inline) <= _MAX_WIDTH:
        return inline
    pad = " " * (indent + 4)
    end_pad = " " * indent
    body = "\n".join(f"{pad}{p}," for p in parts)
    return f"pgdm.PartitionSpec(\n{body}\n{end_pad})"


def _format_snapshot(val: object, indent: int) -> str:
    cls_name = type(val).__name__
    assert isinstance(val, _SNAPSHOT_TYPES)
    payload = _format_mapping(val.to_dict(), indent + 4)
    pad = " " * (indent + 4)
    end_pad = " " * indent
    return f"pgdm.{cls_name}.from_dict(\n{pad}{payload}\n{end_pad})"


def _format_value(val: object, indent: int) -> str:
    if (scalar := _format_inline_scalar(val)) is not None:
        return scalar
    if isinstance(val, _SNAPSHOT_TYPES):
        return _format_snapshot(val, indent)
    if isinstance(val, PartitionSpec):
        return _format_partition_spec(val, indent)
    if isinstance(val, Mapping):
        return _format_mapping(val, indent)
    if isinstance(val, (tuple, list)):
        open_ch, close_ch = ("(", ")") if isinstance(val, tuple) else ("[", "]")
        return _format_sequence(val, indent, open_ch=open_ch, close_ch=close_ch)
    return repr(val)  # pragma: no cover - migration op fields are JSON/enum/snapshot primitives


def _format_run_python(op: RunPython, indent: int) -> str:
    fn_name = getattr(op.fn, "__name__", op.name)
    parts = [f"name={_py_str(op.name)}", f"fn={fn_name}"]
    if not op.atomic:
        parts.append("atomic=False")
    if op.target_table is not None:
        parts.append(f"target_table={_py_str(op.target_table)}")
    inline = f"pgdm.RunPython({', '.join(parts)})"
    if indent + len(inline) <= _MAX_WIDTH:
        return inline
    pad = " " * (indent + 4)
    end_pad = " " * indent
    body = "\n".join(f"{pad}{p}," for p in parts)
    return f"pgdm.RunPython(\n{body}\n{end_pad})"


def format_op_expr(op: MigrationOp, *, indent: int = 8) -> str:
    """Format a single `MigrationOp` call across one or multiple indented lines."""
    if isinstance(op, RunPython):
        return _format_run_python(op, indent)
    cls_name = type(op).__name__
    op_fields = fields(op)
    rendered_pairs = [(f.name, _format_value(getattr(op, f.name), indent + 4)) for f in op_fields]
    if all("\n" not in val_s for _, val_s in rendered_pairs):
        args = ", ".join(f"{name}={val_s}" for name, val_s in rendered_pairs)
        inline = f"pgdm.{cls_name}({args})"
        if indent + len(inline) <= _MAX_WIDTH:
            return inline
    pad = " " * (indent + 4)
    end_pad = " " * indent
    lines = [f"pgdm.{cls_name}("]
    for name, val_s in rendered_pairs:
        lines.append(f"{pad}{name}={val_s},")
    lines.append(f"{end_pad})")
    return "\n".join(lines)


def render_migration_source(
    *,
    version: str,
    title: str,
    slug: str,
    ops: Sequence[MigrationOp],
    before_snapshot_hash: str | None = None,
    after_snapshot_hash: str | None = None,
    var_name: str | None = None,
) -> str:
    """Render a human-reviewable, self-contained `pgdm.Migration` Python module."""
    ident = var_name or f"M_{_NON_ALNUM_RE.sub('_', slug).strip('_').upper()}"
    lines = [
        "import pgdorm.migrate as pgdm",
        "",
        f"{ident} = pgdm.Migration(",
        f"    version={_py_str(version)},",
        f"    title={_py_str(title)},",
    ]
    if not ops:
        lines.append("    ops=(),")
    else:
        lines.append("    ops=(")
        for op in ops:
            lines.append(f"        {format_op_expr(op, indent=8)},")
        lines.append("    ),")
    if before_snapshot_hash is not None:
        lines.append(f"    before_snapshot_hash={_py_str(before_snapshot_hash)},")
    if after_snapshot_hash is not None:
        lines.append(f"    after_snapshot_hash={_py_str(after_snapshot_hash)},")
    lines.extend([")", ""])
    return "\n".join(lines)

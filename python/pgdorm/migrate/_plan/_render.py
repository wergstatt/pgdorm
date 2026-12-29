"""Deterministic, readable multi-line Python migration source renderer."""

import re
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ColumnSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    IndexSnapshot,
    MigrationPlan,
    PartitionSnapshot,
    PolicySnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._plan._op_base import PartitionSpec
from pgdorm.migrate._plan._ops_policy import CreatePolicy
from pgdorm.migrate.enums import (
    CollationProvider,
    ConstraintKind,
    DefaultPrivilegeObject,
    GrantTargetKind,
    PolicyCmd,
    Privilege,
)

_VAR_CLEAN_RE = re.compile(r"[^A-Za-z0-9_]+")
_SNAPSHOT_CLASSES = (
    TableSnapshot,
    ColumnSnapshot,
    FkSnapshot,
    UniqueSnapshot,
    CheckSnapshot,
    TemporalSnapshot,
    ExcludeSnapshot,
    IndexSnapshot,
    PartitionSnapshot,
    PolicySnapshot,
)
_OMIT_NONE_NAME_OPS: frozenset[str] = frozenset(
    {"add_check", "add_unique", "add_exclude", "create_index"}
)
_OMIT_NONE_SCHEMA_OPS: frozenset[str] = frozenset(
    {
        "drop_table",
        "rename_table",
        "rename_column",
        "add_foreign_key",
        "drop_constraint",
        "grant_table",
        "revoke_table",
        "set_comment",
        "create_partitions",
        "sync_type_table",
        "create_extension",
        "create_collation",
        "drop_collation",
        "create_append_only_trigger",
        "drop_append_only_trigger",
        "reindex_index",
        "alter_table_storage_params",
    }
)
_OMIT_NONE_OPT_FIELDS: frozenset[str] = frozenset(
    {"old_type", "old_expr", "using_sql", "constraint_name", "using_index", "target_table"}
)


def _quote_str(value: str) -> str:
    body = (
        value.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    )
    if value.count('"') > value.count("'"):
        return "'" + body.replace("'", "\\'") + "'"
    return '"' + body.replace('"', '\\"') + '"'


def _render_json_mapping(val: Mapping[object, object], indent: int) -> str:
    if not val:
        return "{}"
    inline = (
        "{"
        + ", ".join(f"{_quote_str(str(k))}: {_render_json_value(v, 0)}" for k, v in val.items())
        + "}"
    )
    if "\n" not in inline and len(inline) + indent <= 96:
        return inline
    pad, inner = " " * indent, " " * (indent + 4)
    body = [
        f"{inner}{_quote_str(str(k))}: {_render_json_value(v, indent + 4)}," for k, v in val.items()
    ]
    return "\n".join(["{", *body, f"{pad}}}"])


def _render_json_seq(val: list[object] | tuple[object, ...], indent: int) -> str:
    if not val:
        return "[]"
    inline = "[" + ", ".join(_render_json_value(x, 0) for x in val) + "]"
    if "\n" not in inline and len(inline) + indent <= 96:
        return inline
    pad, inner = " " * indent, " " * (indent + 4)
    body = [f"{inner}{_render_json_value(x, indent + 4)}," for x in val]
    return "\n".join(["[", *body, f"{pad}]"])


def _render_json_value(val: object, indent: int) -> str:
    if val is None or isinstance(val, (bool, int, float)):
        return repr(val)
    if isinstance(val, StrEnum):
        return _quote_str(str(val.value))
    if isinstance(val, str):
        return _quote_str(val)
    if isinstance(val, Mapping):
        return _render_json_mapping(val, indent)
    if isinstance(val, (list, tuple)):
        return _render_json_seq(val, indent)
    return repr(val)


def _render_partition_spec(val: PartitionSpec) -> str:
    parts = [f"name={_quote_str(val.name)}"]
    if val.is_default:
        parts.append("is_default=True")
    if val.for_values is not None:
        parts.append(f"for_values={_quote_str(val.for_values)}")
    return f"pgdm.PartitionSpec({', '.join(parts)})"


def _render_tuple_arg(val: tuple[object, ...], indent: int) -> str:
    if not val:
        return "()"
    rendered = [_render_arg_value(x, indent + 4) for x in val]
    if len(val) == 1 and "\n" not in rendered[0] and len(rendered[0]) + indent <= 88:
        return f"({rendered[0]},)"
    inline = "(" + ", ".join(rendered) + ")"
    if "\n" not in inline and len(inline) + indent <= 92:
        return inline
    inner, pad = " " * (indent + 4), " " * indent
    items = "\n".join(f"{inner}{item}," for item in rendered)
    return f"(\n{items}\n{pad})"


@runtime_checkable
class _HasDunderName(Protocol):
    __name__: str


@runtime_checkable
class _HasOpKind(Protocol):
    op_kind: str


def _render_scalar_arg(val: object) -> str | None:
    if isinstance(val, (Privilege, DefaultPrivilegeObject)):
        return _quote_str(str(val.value))
    if isinstance(val, (CollationProvider, ConstraintKind, GrantTargetKind, PolicyCmd)):
        return f"pgdm.enums.{type(val).__name__}.{val.name}"
    if isinstance(val, StrEnum):
        return _quote_str(str(val.value))
    if isinstance(val, str):
        return _quote_str(val)
    if callable(val):
        return val.__name__ if isinstance(val, _HasDunderName) else "_fn"
    return None


def _render_arg_value(val: object, indent: int) -> str:
    if isinstance(val, _SNAPSHOT_CLASSES):
        cls_name = type(val).__name__
        body = _render_json_value(val.to_dict(), indent + 4)
        return f"pgdm.{cls_name}.from_dict(\n{' ' * (indent + 4)}{body},\n{' ' * indent})"
    if isinstance(val, PartitionSpec):
        return _render_partition_spec(val)
    if isinstance(val, tuple):
        return _render_tuple_arg(val, indent)
    scalar = _render_scalar_arg(val)
    return scalar if scalar is not None else repr(val)


def _should_omit_field(op_kind: str, field_name: str, val: object) -> bool:
    if field_name == "columns" and op_kind in ("grant_table", "revoke_table") and val == ():
        return True
    if (
        field_name in ("set_params", "reset_params")
        and op_kind == "alter_table_storage_params"
        and val == ()
    ):
        return True
    if val is not None:
        return False
    if field_name == "name" and op_kind in _OMIT_NONE_NAME_OPS:
        return True
    if field_name == "schema" and op_kind in _OMIT_NONE_SCHEMA_OPS:
        return True
    return field_name in _OMIT_NONE_OPT_FIELDS


def _op_render_kwargs(op: object) -> list[tuple[str, object]]:
    if isinstance(op, CreatePolicy):
        return [("table", op.table), ("policy", op.policy)]
    if not is_dataclass(op) or isinstance(op, type):
        return []  # pragma: no cover  # defensive: MigrationOp instances are dataclasses
    op_kind = op.op_kind if isinstance(op, _HasOpKind) else ""
    pairs: list[tuple[str, object]] = []
    for f in fields(op):
        val = getattr(op, f.name)
        if not _should_omit_field(op_kind, f.name, val):
            pairs.append((f.name, val))
    return pairs


def _render_op(op: object, indent: int = 8) -> str:
    cls_name = type(op).__name__
    pad = " " * indent
    inner = " " * (indent + 4)
    kwargs = _op_render_kwargs(op)
    rendered_parts = [f"{k}={_render_arg_value(v, indent + 4)}" for k, v in kwargs]
    inline = f"{pad}pgdm.{cls_name}({', '.join(rendered_parts)}),"
    op_kind = op.op_kind if isinstance(op, _HasOpKind) else ""
    if "\n" not in inline and len(inline) <= 100 and op_kind != "run_python":
        return inline
    body = "\n".join(f"{inner}{part}," for part in rendered_parts)
    return f"{pad}pgdm.{cls_name}(\n{body}\n{pad}),"


def _default_var_name(plan: MigrationPlan) -> str:
    clean = _VAR_CLEAN_RE.sub("_", plan.slug).strip("_").upper()
    return f"M_{clean}"


def render_python_migration(
    plan: MigrationPlan,
    *,
    var_name: str | None = None,
) -> str:
    """Render a `MigrationPlan` as deterministic, executable Python migration source code."""
    vname = var_name or _default_var_name(plan)
    lines: list[str] = [
        f'"""Migration {plan.slug}."""',
        "",
        "import pgdorm.migrate as pgdm",
        "",
        f"{vname} = pgdm.Migration(",
        f"    version={_quote_str(plan.version)},",
        f"    title={_quote_str(plan.title)},",
    ]
    if not plan.ops:
        lines.append("    ops=(),")
    else:
        lines.append("    ops=(")
        for op in plan.ops:
            lines.append(_render_op(op, indent=8))
        lines.append("    ),")
    if plan.before_snapshot_hash is not None:
        lines.append(f"    before_snapshot_hash={_quote_str(plan.before_snapshot_hash)},")
    if plan.after_snapshot_hash is not None:
        lines.append(f"    after_snapshot_hash={_quote_str(plan.after_snapshot_hash)},")
    lines.append(")")
    lines.append("")
    return "\n".join(lines)

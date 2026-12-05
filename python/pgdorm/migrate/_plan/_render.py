import re
from dataclasses import fields
from enum import StrEnum

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ColumnSnapshot,
    FkSnapshot,
    IndexSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._plan._manifest import MigrationPlan
from pgdorm.migrate._plan._ops import MigrationOp, RunPython

_SNAPSHOT_TYPES = (
    TableSnapshot,
    ColumnSnapshot,
    TemporalSnapshot,
    FkSnapshot,
    CheckSnapshot,
    UniqueSnapshot,
    IndexSnapshot,
)


def render_python_migration(plan: MigrationPlan, *, var_name: str | None = None) -> str:
    """Render a self-contained, type-check-clean `pgm.Migration` data value from `plan`."""
    ident = var_name or f"M_{re.sub(r'[^0-9A-Za-z]+', '_', plan.slug).strip('_').upper()}"
    lines = [
        "import pgdorm.migrate as pgm",
        "",
        f"{ident} = pgm.Migration(",
        f"    version={plan.version!r},",
        f"    title={plan.title!r},",
        "    ops=(",
    ]
    for op in plan.ops:
        lines.append(f"        {_render_op_expr(op)},")
    lines.append("    ),")
    if plan.before_snapshot_hash is not None:
        lines.append(f"    before_snapshot_hash={plan.before_snapshot_hash!r},")
    if plan.after_snapshot_hash is not None:
        lines.append(f"    after_snapshot_hash={plan.after_snapshot_hash!r},")
    lines.extend([")", ""])
    return "\n".join(lines)


def _render_value(val: object) -> str:
    if isinstance(val, _SNAPSHOT_TYPES):
        return f"pgm.{type(val).__name__}.from_dict({val.to_dict()!r})"
    if isinstance(val, StrEnum):
        return f"pgm.enums.{type(val).__name__}.{val.name}"
    return repr(val)


def _render_op_expr(op: MigrationOp) -> str:
    if isinstance(op, RunPython):
        fn_name = getattr(op.fn, "__name__", op.name)
        return f"pgm.RunPython(name={op.name!r}, fn={fn_name})"
    args = ", ".join(f"{f.name}={_render_value(getattr(op, f.name))}" for f in fields(op))
    return f"pgm.{type(op).__name__}({args})"

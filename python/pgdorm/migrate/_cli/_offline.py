from collections.abc import Sequence

from pgdorm.migrate._catalog import SchemaSnapshot, snapshot_from_tables
from pgdorm.migrate._plan import (
    AddColumn,
    CreateTable,
    DropColumn,
    DropTable,
    MigrationApp,
    MigrationOp,
    MigrationPlan,
    RenameColumn,
    RenameTable,
    apply_ops,
    compile_plan,
    diff_snapshots,
)


def _parse_col_rename(spec: str) -> tuple[str, str, str]:
    if "." not in spec or "=" not in spec:
        raise ValueError(f"Invalid --rename {spec!r}: expected 'table.old_col=new_col'")
    lhs, new_col = spec.split("=", 1)
    table, old_col = lhs.split(".", 1)
    if not table or not old_col or not new_col:
        raise ValueError(f"Invalid --rename {spec!r}: expected 'table.old_col=new_col'")
    return table, old_col, new_col


def _parse_table_rename(spec: str) -> tuple[str, str]:
    if "=" not in spec:
        raise ValueError(f"Invalid --rename-table {spec!r}: expected 'old_table=new_table'")
    old_t, new_t = spec.split("=", 1)
    if not old_t or not new_t:
        raise ValueError(f"Invalid --rename-table {spec!r}: expected 'old_table=new_table'")
    return old_t, new_t


def apply_rename_overrides(
    ops: Sequence[MigrationOp],
    *,
    renames: Sequence[str] = (),
    rename_tables: Sequence[str] = (),
) -> tuple[MigrationOp, ...]:
    """Replace matching Drop+Add pairs with explicit RenameColumn / RenameTable ops."""
    if not renames and not rename_tables:
        return tuple(ops)

    col_specs = [_parse_col_rename(r) for r in renames]
    tbl_specs = [_parse_table_rename(r) for r in rename_tables]
    result: list[MigrationOp] = list(ops)

    for table, old_col, new_col in col_specs:
        drop_idx = next(
            (
                i
                for i, op in enumerate(result)
                if isinstance(op, DropColumn) and op.table == table and op.column == old_col
            ),
            None,
        )
        add_idx = next(
            (
                i
                for i, op in enumerate(result)
                if isinstance(op, AddColumn) and op.table == table and op.column.name == new_col
            ),
            None,
        )
        if drop_idx is not None and add_idx is not None:
            result = [op for i, op in enumerate(result) if i not in {drop_idx, add_idx}]
            result.append(RenameColumn(table=table, old_name=old_col, new_name=new_col))

    for old_t, new_t in tbl_specs:
        drop_idx = next(
            (i for i, op in enumerate(result) if isinstance(op, DropTable) and op.table == old_t),
            None,
        )
        add_idx = next(
            (
                i
                for i, op in enumerate(result)
                if isinstance(op, CreateTable) and op.table.name == new_t
            ),
            None,
        )
        if drop_idx is not None and add_idx is not None:
            result = [op for i, op in enumerate(result) if i not in {drop_idx, add_idx}]
            result.append(RenameTable(old_name=old_t, new_name=new_t))

    return tuple(result)


def format_rename_hints(ops: Sequence[MigrationOp]) -> str:
    dropped: dict[str, list[str]] = {}
    added: dict[str, list[str]] = {}
    for op in ops:
        if isinstance(op, DropColumn):
            dropped.setdefault(op.table, []).append(op.column)
        elif isinstance(op, AddColumn):
            added.setdefault(op.table, []).append(op.column.name)
    hints: list[tuple[str, str, str]] = [
        (table, old_col, new_col)
        for table, old_cols in sorted(dropped.items())
        for old_col in old_cols
        for new_col in added.get(table, ())
    ]
    if not hints:
        return ""
    lines = ["", "Potential renames detected (pass --rename to preserve data):"]
    for table, old_col, new_col in hints:
        lines.append(
            f"  - {table}.{old_col} -> {table}.{new_col} "
            f"(try: --rename {table}.{old_col}={new_col})"
        )
    return "\n".join(lines)


def plan_offline(
    app: MigrationApp,
    *,
    schema: str,
    title: str,
    ignore_tables: frozenset[str] = frozenset(),
    renames: Sequence[str] = (),
    rename_tables: Sequence[str] = (),
) -> MigrationPlan:
    """Replay ``app.migrations`` in memory from empty and diff against ``app.tables``."""
    current = SchemaSnapshot(schema=schema, tables=frozendict())
    for mig in app.migrations:
        current = apply_ops(current, mig.ops)
    target = snapshot_from_tables(*app.tables, schema=schema)
    if ignore_tables:
        current = SchemaSnapshot(
            schema=current.schema,
            tables=frozendict({k: v for k, v in current.tables.items() if k not in ignore_tables}),
        )
        target = SchemaSnapshot(
            schema=target.schema,
            tables=frozendict({k: v for k, v in target.tables.items() if k not in ignore_tables}),
        )
    raw_ops = diff_snapshots(current, target)
    ops = apply_rename_overrides(raw_ops, renames=renames, rename_tables=rename_tables)
    return compile_plan(ops, schema=schema, title=title, online=app.online)

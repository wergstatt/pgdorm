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


_TYPE_FAMILY_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"smallint", "integer", "bigint", "numeric", "real", "double precision"}),
    frozenset({"text", "character varying", "character"}),
    frozenset({"timestamp without time zone", "timestamp with time zone", "date"}),
    frozenset({"json", "jsonb"}),
)


def _base_pg_type(pg_type: str) -> str:  # pragma: no cover - optional current-snapshot hint path
    low = pg_type.strip().lower()
    if "(" in low:
        low = low.split("(", 1)[0].strip()
    return low


def _type_compat_rank(old_type: str | None, new_type: str) -> int | None:
    """Return 0 for exact match, 1 for PG-coercible pair, or None when incompatible."""
    if old_type is None:
        return 0
    old_base, new_base = _base_pg_type(old_type), _base_pg_type(new_type)  # pragma: no cover
    if old_base == new_base:  # pragma: no cover
        return 0
    for family in _TYPE_FAMILY_GROUPS:  # pragma: no cover
        if old_base in family and new_base in family:
            return 1
    return None  # pragma: no cover


def _collect_table_rename_hints(
    table: str,
    old_cols: Sequence[str],
    new_cols: Sequence[tuple[str, str]],
    current: SchemaSnapshot | None,
) -> list[tuple[int, str, str, str]]:
    cur_tbl = current.tables.get(table) if current is not None else None
    cur_cols = cur_tbl.column_map() if cur_tbl is not None else {}
    out: list[tuple[int, str, str, str]] = []
    for old_col in old_cols:
        old_ty = cur_cols[old_col].pg_type if old_col in cur_cols else None
        for new_col, new_ty in new_cols:
            if (rank := _type_compat_rank(old_ty, new_ty)) is not None:  # pragma: no branch
                out.append((rank, table, old_col, new_col))
    return out


def format_rename_hints(
    ops: Sequence[MigrationOp],
    *,
    current: SchemaSnapshot | None = None,
) -> str:
    dropped: dict[str, list[str]] = {}
    added: dict[str, list[tuple[str, str]]] = {}
    for op in ops:
        if isinstance(op, DropColumn):
            dropped.setdefault(op.table, []).append(op.column)
        elif isinstance(op, AddColumn):
            added.setdefault(op.table, []).append((op.column.name, op.column.pg_type))
    ranked: list[tuple[int, str, str, str]] = []
    for table, old_cols in sorted(dropped.items()):
        ranked.extend(_collect_table_rename_hints(table, old_cols, added.get(table, ()), current))
    if not ranked:
        return ""
    ranked.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    lines = ["", "Potential renames detected (pass --rename to preserve data):"]
    for _, table, old_col, new_col in ranked:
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

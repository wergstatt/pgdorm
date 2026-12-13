from collections.abc import Callable, Sequence
from dataclasses import replace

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
    discover_migrations,
    verify_migration_chain,
)


def _split_rename(spec: str, *, flag: str, expected: str) -> tuple[str, str]:
    lhs, sep, rhs = spec.partition("=")
    if not sep or not lhs or not rhs:
        raise ValueError(f"Invalid {flag} {spec!r}: expected {expected!r}")
    return lhs, rhs


def _parse_col_rename(spec: str) -> tuple[str, str, str]:
    lhs, new_col = _split_rename(spec, flag="--rename", expected="table.old_col=new_col")
    table, dot, old_col = lhs.partition(".")
    if not dot or not table or not old_col:
        raise ValueError(f"Invalid --rename {spec!r}: expected 'table.old_col=new_col'")
    return table, old_col, new_col


def _replace_pair(
    ops: list[MigrationOp],
    is_drop: Callable[[MigrationOp], bool],
    is_add: Callable[[MigrationOp], bool],
    replacement: MigrationOp,
) -> list[MigrationOp]:
    drop_idx = next((i for i, op in enumerate(ops) if is_drop(op)), None)
    add_idx = next((i for i, op in enumerate(ops) if is_add(op)), None)
    if drop_idx is None or add_idx is None:
        return ops
    return [op for i, op in enumerate(ops) if i not in {drop_idx, add_idx}] + [replacement]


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
    tbl_specs = [
        _split_rename(r, flag="--rename-table", expected="old_table=new_table")
        for r in rename_tables
    ]
    result = list(ops)
    for table, old_col, new_col in col_specs:
        result = _replace_pair(
            result,
            lambda op, t=table, c=old_col: (
                isinstance(op, DropColumn) and op.table == t and op.column == c
            ),
            lambda op, t=table, c=new_col: (
                isinstance(op, AddColumn) and op.table == t and op.column.name == c
            ),
            RenameColumn(table=table, old_name=old_col, new_name=new_col),
        )
    for old_t, new_t in tbl_specs:
        result = _replace_pair(
            result,
            lambda op, t=old_t: isinstance(op, DropTable) and op.table == t,
            lambda op, t=new_t: isinstance(op, CreateTable) and op.table.name == t,
            RenameTable(old_name=old_t, new_name=new_t),
        )
    return tuple(result)


_TYPE_FAMILY_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"smallint", "integer", "bigint", "numeric", "real", "double precision"}),
    frozenset({"text", "character varying", "character"}),
    frozenset({"timestamp without time zone", "timestamp with time zone", "date"}),
    frozenset({"json", "jsonb"}),
)


def _type_compat_rank(old_type: str | None, new_type: str) -> int | None:
    """Return 0 for exact match, 1 for PG-coercible pair, or None when incompatible."""
    if old_type is None:
        return 0
    old_base = old_type.strip().lower().split("(", 1)[0].strip()  # pragma: no cover
    new_base = new_type.strip().lower().split("(", 1)[0].strip()  # pragma: no cover
    if old_base == new_base:  # pragma: no cover
        return 0
    if any(old_base in fam and new_base in fam for fam in _TYPE_FAMILY_GROUPS):  # pragma: no cover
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
    ops: Sequence[MigrationOp], *, current: SchemaSnapshot | None = None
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
    ranked.sort()
    lines = ["", "Potential renames detected (pass --rename to preserve data):"]
    lines.extend(f"  - {t}.{o} -> {t}.{n} (try: --rename {t}.{o}={n})" for _, t, o, n in ranked)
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
    migs = app.migrations or (
        discover_migrations(app.migrations_path) if app.migrations_path.is_dir() else ()
    )
    verify_migration_chain(migs)
    current = SchemaSnapshot(schema=schema, tables=frozendict())
    for mig in migs:
        current = apply_ops(current, mig.ops)
    target = snapshot_from_tables(
        *app.tables, views=app.views, routines=app.routines, schema=schema
    )
    if ignore_tables:
        current = replace(
            current,
            tables=frozendict({k: v for k, v in current.tables.items() if k not in ignore_tables}),
        )
        target = replace(
            target,
            tables=frozendict({k: v for k, v in target.tables.items() if k not in ignore_tables}),
        )
    ops = apply_rename_overrides(
        diff_snapshots(current, target), renames=renames, rename_tables=rename_tables
    )
    # Offline plans omit snapshot hashes because PG canonicalization and live extensions need a DB.
    return compile_plan(ops, schema=schema, title=title, online=app.online)

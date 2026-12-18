"""Rename override substitution and type/column-overlap hint ranking for migration plans."""

from collections.abc import Callable, Sequence

from pgdorm.migrate._catalog import SchemaSnapshot, TableSnapshot, normalize_pg_type
from pgdorm.migrate._plan._op_base import resolve_table_key, split_table
from pgdorm.migrate._plan._ops import (
    AddColumn,
    CreateTable,
    DropColumn,
    DropTable,
    MigrationOp,
    RenameColumn,
    RenameTable,
)
from pgdorm.migrate._plan._order import order_ops_by_dependencies

__all__ = [
    "apply_rename_overrides",
    "format_rename_hints",
]

_TYPE_FAMILY_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"smallint", "integer", "bigint", "numeric", "real", "double precision"}),
    frozenset({"text", "character varying", "character"}),
    frozenset({"timestamp without time zone", "timestamp with time zone", "date"}),
)


def _split_rename(spec: str, *, flag: str, expected: str) -> tuple[str, str]:
    lhs, sep, rhs = spec.partition("=")
    if not sep or not lhs or not rhs:
        raise ValueError(f"Invalid {flag} {spec!r}: expected {expected!r}")
    return lhs, rhs


def _validate_table_ref(raw: str, *, flag: str, spec: str, expected: str) -> None:
    if raw.count(".") > 1 or any(not seg for seg in raw.split(".")):
        raise ValueError(f"Invalid {flag} {spec!r}: expected {expected!r}")


def _parse_col_rename(spec: str, default_schema: str) -> tuple[str, str, str, str, bool]:
    lhs, new_col = _split_rename(spec, flag="--rename", expected="table.old_col=new_col")
    if "." not in lhs or "." in new_col:
        raise ValueError(f"Invalid --rename {spec!r}: expected 'table.old_col=new_col'")
    raw_table, old_col = lhs.rsplit(".", 1)
    if not old_col:
        raise ValueError(f"Invalid --rename {spec!r}: expected 'table.old_col=new_col'")
    _validate_table_ref(raw_table, flag="--rename", spec=spec, expected="table.old_col=new_col")
    eff_schema, bare_table = split_table(raw_table, default_schema)
    return eff_schema, bare_table, old_col, new_col, "." in raw_table


def _parse_table_rename(spec: str, default_schema: str) -> tuple[str, str, str, bool]:
    raw_old, raw_new = _split_rename(spec, flag="--rename-table", expected="old_table=new_table")
    _validate_table_ref(raw_old, flag="--rename-table", spec=spec, expected="old_table=new_table")
    _validate_table_ref(raw_new, flag="--rename-table", spec=spec, expected="old_table=new_table")
    old_sch, old_bare = split_table(raw_old, default_schema)
    if "." in raw_new:
        new_sch, new_bare = split_table(raw_new, default_schema)
        if new_sch != old_sch:
            raise ValueError(
                f"Invalid --rename-table {spec!r}: cross-schema rename "
                f"{old_sch!r} -> {new_sch!r} is not supported"
            )
    else:
        new_bare = raw_new
    return old_sch, old_bare, new_bare, ("." in raw_old or "." in raw_new)


def _replace_pair(
    ops: list[MigrationOp],
    is_drop: Callable[[MigrationOp], bool],
    is_add: Callable[[MigrationOp], bool],
    replacement: MigrationOp,
) -> tuple[list[MigrationOp], bool]:
    drop_idx = next((i for i, op in enumerate(ops) if is_drop(op)), None)
    add_idx = next((i for i, op in enumerate(ops) if is_add(op)), None)
    if drop_idx is None or add_idx is None:
        return ops, False
    return [op for i, op in enumerate(ops) if i not in {drop_idx, add_idx}] + [replacement], True


def _apply_col_renames(
    result: list[MigrationOp],
    col_specs: Sequence[tuple[str, str, str, str, str, bool]],
    schema: str,
    unmatched: list[str],
) -> list[MigrationOp]:
    for raw_spec, eff_sch, bare, old_col, new_col, explicit_sch in col_specs:
        op_schema = eff_sch if (explicit_sch or eff_sch != schema) else None
        result, hit = _replace_pair(
            result,
            lambda op, s=eff_sch, t=bare, c=old_col: (
                isinstance(op, DropColumn)
                and split_table(op._table_str(), schema) == (s, t)
                and op._col_str() == c
            ),
            lambda op, s=eff_sch, t=bare, c=new_col: (
                isinstance(op, AddColumn)
                and split_table(op._table_str(), schema) == (s, t)
                and op.column.name == c
            ),
            RenameColumn(table=bare, old_name=old_col, new_name=new_col, schema=op_schema),
        )
        if not hit:
            unmatched.append(f"--rename {raw_spec!r}")
    return result


def _apply_table_renames(
    result: list[MigrationOp],
    tbl_specs: Sequence[tuple[str, str, str, str, bool]],
    schema: str,
    unmatched: list[str],
) -> list[MigrationOp]:
    for raw_spec, eff_sch, old_bare, new_bare, explicit_sch in tbl_specs:
        op_schema = eff_sch if (explicit_sch or eff_sch != schema) else None
        result, hit = _replace_pair(
            result,
            lambda op, s=eff_sch, t=old_bare: (
                isinstance(op, DropTable)
                and split_table(op._table_str(), schema, op.schema) == (s, t)
            ),
            lambda op, s=eff_sch, t=new_bare: (
                isinstance(op, CreateTable)
                and split_table(op.table.name, schema, op.table.schema) == (s, t)
            ),
            RenameTable(old_name=old_bare, new_name=new_bare, schema=op_schema),
        )
        if not hit:
            unmatched.append(f"--rename-table {raw_spec!r}")
    return result


def apply_rename_overrides(
    ops: Sequence[MigrationOp],
    *,
    schema: str = "public",
    current: SchemaSnapshot | None = None,
    renames: Sequence[str] = (),
    rename_tables: Sequence[str] = (),
) -> tuple[MigrationOp, ...]:
    """Replace matching Drop+Add pairs with RenameColumn / RenameTable and re-order by deps."""
    if not renames and not rename_tables:
        return tuple(ops)

    col_specs = [(r, *_parse_col_rename(r, schema)) for r in renames]
    tbl_specs = [(r, *_parse_table_rename(r, schema)) for r in rename_tables]
    unmatched: list[str] = []
    result = _apply_col_renames(list(ops), col_specs, schema, unmatched)
    result = _apply_table_renames(result, tbl_specs, schema, unmatched)
    if unmatched:
        raise ValueError(
            f"Rename override(s) matched no Drop/Add pair in plan: {', '.join(unmatched)}"
        )
    return tuple(order_ops_by_dependencies(result, schema=schema, current=current))


def _type_compat_rank(old_type: str | None, new_type: str) -> int | None:
    if old_type is None:
        return 0
    old_base = old_type.strip().lower().split("(", 1)[0].strip()
    new_base = new_type.strip().lower().split("(", 1)[0].strip()
    if old_base == new_base:
        return 0
    if any(old_base in fam and new_base in fam for fam in _TYPE_FAMILY_GROUPS):
        return 1
    return None


def _collect_col_rename_hints(
    table: str,
    old_cols: Sequence[str],
    new_cols: Sequence[tuple[str, str]],
    current: SchemaSnapshot | None,
) -> list[tuple[int, str, str, str]]:
    cur_tbl = current.tables.get(resolve_table_key(current, table)) if current is not None else None
    cur_cols = cur_tbl.column_map() if cur_tbl is not None else {}
    out: list[tuple[int, str, str, str]] = []
    for old_col in old_cols:
        old_ty = cur_cols[old_col].pg_type if old_col in cur_cols else None
        for new_col, new_ty in new_cols:
            if (rank := _type_compat_rank(old_ty, new_ty)) is not None:
                out.append((rank, table, old_col, new_col))
    return out


def _table_col_signatures(tbl: TableSnapshot) -> frozenset[tuple[str, str]]:
    pk_name = f"{tbl.name}_id"
    return frozenset(
        (c.name, normalize_pg_type(c.pg_type))
        for c in tbl.columns
        if not (c.primary_key and c.name == pk_name)
    )


def _jaccard_overlap(
    old_sigs: frozenset[tuple[str, str]], new_sigs: frozenset[tuple[str, str]]
) -> float | None:
    union = old_sigs | new_sigs
    if not union:
        return None
    inter = old_sigs & new_sigs
    return len(inter) / len(union) if len(inter) * 2 >= len(union) else None


def _display_table(sch: str, bare: str, default_schema: str) -> str:
    return f"{sch}.{bare}" if sch != default_schema else bare


def _table_hints_for_dropped(
    old_sch: str,
    old_bare: str,
    old_sigs: frozenset[tuple[str, str]],
    created: Sequence[tuple[str, str, TableSnapshot]],
    default_schema: str,
) -> list[tuple[float, str, str]]:
    out: list[tuple[float, str, str]] = []
    for new_sch, new_bare, new_tbl in created:
        if new_sch != old_sch:
            continue
        if (score := _jaccard_overlap(old_sigs, _table_col_signatures(new_tbl))) is not None:
            out.append(
                (
                    -score,
                    _display_table(old_sch, old_bare, default_schema),
                    _display_table(new_sch, new_bare, default_schema),
                )
            )
    return out


def _collect_table_rename_pair_hints(
    ops: Sequence[MigrationOp], current: SchemaSnapshot | None
) -> list[tuple[float, str, str]]:
    if current is None:
        return []
    default_schema = current.schema
    dropped = [
        split_table(op._table_str(), default_schema, op.schema)
        for op in ops
        if isinstance(op, DropTable)
    ]
    created = [
        (*split_table(op.table.name, default_schema, op.table.schema), op.table)
        for op in ops
        if isinstance(op, CreateTable)
    ]
    matches: list[tuple[float, str, str]] = []
    for old_sch, old_bare in dropped:
        cur_tbl = current.tables.get(resolve_table_key(current, f"{old_sch}.{old_bare}", old_sch))
        if cur_tbl is not None:
            matches.extend(
                _table_hints_for_dropped(
                    old_sch, old_bare, _table_col_signatures(cur_tbl), created, default_schema
                )
            )
    matches.sort()
    return matches


def format_rename_hints(
    ops: Sequence[MigrationOp], *, current: SchemaSnapshot | None = None
) -> str:
    """Format actionable `--rename` and `--rename-table` hints for Drop+Add pairs."""
    dropped: dict[str, list[str]] = {}
    added: dict[str, list[tuple[str, str]]] = {}
    for op in ops:
        if isinstance(op, DropColumn):
            dropped.setdefault(op._table_str(), []).append(op._col_str())
        elif isinstance(op, AddColumn):
            added.setdefault(op._table_str(), []).append((op.column.name, op.column.pg_type))
    col_ranked: list[tuple[int, str, str, str]] = []
    for table, old_cols in sorted(dropped.items()):
        col_ranked.extend(_collect_col_rename_hints(table, old_cols, added.get(table, ()), current))
    tbl_ranked = _collect_table_rename_pair_hints(ops, current)
    if not col_ranked and not tbl_ranked:
        return ""
    col_ranked.sort()
    lines = ["", "Potential renames detected (pass --rename / --rename-table to preserve data):"]
    lines.extend(
        f"  - {old_d} -> {new_d} (try: --rename-table {old_d}={new_d})"
        for _, old_d, new_d in tbl_ranked
    )
    lines.extend(f"  - {t}.{o} -> {t}.{n} (try: --rename {t}.{o}={n})" for _, t, o, n in col_ranked)
    return "\n".join(lines)

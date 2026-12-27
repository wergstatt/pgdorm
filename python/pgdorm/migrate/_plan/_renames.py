"""Type-aware column & Jaccard table rename hints and `--rename` / `--rename-table` rewriters."""

from collections.abc import Sequence

from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    normalize_pg_type,
)
from pgdorm.migrate._plan._op_base import PlanOp, is_safe_type_widening, resolve_op_target
from pgdorm.migrate._plan._ops_columns import AddColumn, DropColumn, RenameColumn
from pgdorm.migrate._plan._ops_table import CreateTable, DropTable, RenameTable
from pgdorm.migrate._plan._order import order_ops_by_dependencies


def _type_compat_rank(old_type: str | None, new_type: str) -> int | None:
    if old_type is None:
        return 1
    o = normalize_pg_type(old_type)
    n = normalize_pg_type(new_type)
    if o == n:
        return 0
    if is_safe_type_widening(o, n):
        return 1
    int_types = {"smallint", "integer", "bigint"}
    str_types = {"text", "character varying"}
    if (o in int_types and n in int_types) or (
        (o in str_types or o.startswith("character varying("))
        and (n in str_types or n.startswith("character varying("))
    ):
        return 1
    return None


def _table_non_pk_cols(tbl: TableSnapshot) -> set[str]:
    pk = set(tbl.primary_key_columns)
    return {c.name for c in tbl.columns if not c.primary_key and c.name not in pk}


def _collect_drop_create_tables(
    ops: Sequence[PlanOp],
    current: SchemaSnapshot,
    cur_map: dict[tuple[str, str], TableSnapshot],
) -> tuple[list[tuple[str, str, TableSnapshot]], list[tuple[str, str, TableSnapshot]]]:
    dropped_tbls: list[tuple[str, str, TableSnapshot]] = []
    created_tbls: list[tuple[str, str, TableSnapshot]] = []
    for op in ops:
        if isinstance(op, DropTable):
            sch, bare = resolve_op_target(
                op.table, current.schema, explicit_schema=op.schema, current=current
            )
            tbl = cur_map.get((sch, bare))
            if tbl is not None:
                dropped_tbls.append((sch, bare, tbl))
        elif isinstance(op, CreateTable):
            sch = op.table.schema or current.schema
            created_tbls.append((sch, op.table.name, op.table))
    return dropped_tbls, created_tbls


def _table_jaccard_match(d_cols: set[str], c_tbl: TableSnapshot) -> bool:
    c_cols = _table_non_pk_cols(c_tbl)
    if not c_cols:
        return False
    return (len(d_cols & c_cols) / len(d_cols | c_cols)) >= 0.5


def _hints_for_dropped_table(
    d_sch: str,
    d_name: str,
    d_tbl: TableSnapshot,
    created_tbls: list[tuple[str, str, TableSnapshot]],
    *,
    multi: bool,
) -> list[str]:
    d_cols = _table_non_pk_cols(d_tbl)
    if not d_cols:
        return []
    old_lbl = f"{d_sch}.{d_name}" if multi else d_name
    out: list[str] = []
    for c_sch, c_name, c_tbl in created_tbls:
        if c_sch == d_sch and _table_jaccard_match(d_cols, c_tbl):
            new_lbl = f"{c_sch}.{c_name}" if multi else c_name
            out.append(f"  - {old_lbl} -> {new_lbl} (try: --rename-table {old_lbl}={new_lbl})")
    return out


def _find_table_hints(ops: Sequence[PlanOp], current: SchemaSnapshot | None) -> list[str]:
    if current is None:
        return []
    cur_map = {
        (tbl.schema or (k.split(".", 1)[0] if "." in k else current.schema), tbl.name): tbl
        for k, tbl in current.tables.items()
    }
    dropped_tbls, created_tbls = _collect_drop_create_tables(ops, current, cur_map)
    multi = len({s for s, _ in cur_map} | {s for s, _, _ in created_tbls}) > 1
    hints: list[str] = []
    for d_sch, d_name, d_tbl in dropped_tbls:
        hints.extend(_hints_for_dropped_table(d_sch, d_name, d_tbl, created_tbls, multi=multi))
    return hints


def _col_type_lookup(current: SchemaSnapshot | None, table_ref: str, col_name: str) -> str | None:
    if current is None:
        return None
    bare = table_ref.split(".", 1)[-1]
    tbl = current.tables.get(table_ref) or current.tables.get(bare)
    if tbl is None:
        tbl = next((t for t in current.tables.values() if t.name == bare), None)
    if tbl is None:
        return None
    col = tbl.column_map().get(col_name)
    return col.pg_type if col is not None else None


def _rank_table_col_pairs(
    tbl: str,
    dropped: list[str],
    added: list[ColumnSnapshot],
    current: SchemaSnapshot | None,
) -> list[tuple[int, str, str, str]]:
    out: list[tuple[int, str, str, str]] = []
    for d_col in dropped:
        old_ty = _col_type_lookup(current, tbl, d_col)
        for a_col in added:
            rank = _type_compat_rank(old_ty, a_col.pg_type)
            if rank is not None:
                out.append((rank, tbl, d_col, a_col.name))
    return out


def _find_column_hints(ops: Sequence[PlanOp], current: SchemaSnapshot | None) -> list[str]:
    drops_by_tbl: dict[str, list[str]] = {}
    adds_by_tbl: dict[str, list[ColumnSnapshot]] = {}
    for op in ops:
        if isinstance(op, DropColumn):
            drops_by_tbl.setdefault(op.table, []).append(op.column)
        elif isinstance(op, AddColumn):
            adds_by_tbl.setdefault(op.table, []).append(op.column)

    ranked: list[tuple[int, str, str, str]] = []
    for tbl, dropped in drops_by_tbl.items():
        added = adds_by_tbl.get(tbl, [])
        if added:
            ranked.extend(_rank_table_col_pairs(tbl, dropped, added, current))
    ranked.sort(key=lambda r: (r[0], r[1], r[2], r[3]))
    return [
        f"  - {tbl}.{old_c} -> {tbl}.{new_c} (try: --rename {tbl}.{old_c}={new_c})"
        for _, tbl, old_c, new_c in ranked
    ]


def format_rename_hints(
    ops: Sequence[PlanOp],
    *,
    current: SchemaSnapshot | None = None,
) -> str:
    """Format potential table and column rename hints from Drop/Add pairs in `ops`."""
    lines = [*_find_table_hints(ops, current), *_find_column_hints(ops, current)]
    if not lines:
        return ""
    return "Potential rename(s) detected:\n" + "\n".join(lines)


def _parse_col_rename_spec(spec: str) -> tuple[str | None, str, str, str]:
    if "=" not in spec:
        raise ValueError(f"Invalid --rename '{spec}': expected [schema.]table.old=new")
    lhs, new_col = spec.split("=", 1)
    parts = [p.strip() for p in lhs.split(".")]
    new_c = new_col.strip()
    if "." in new_c or not new_c:
        raise ValueError(f"Invalid --rename '{spec}': new column name must be a bare identifier")
    if len(parts) == 2 and all(parts):
        return None, parts[0], parts[1], new_c
    if len(parts) == 3 and all(parts):
        return parts[0], parts[1], parts[2], new_c
    raise ValueError(f"Invalid --rename '{spec}': expected [schema.]table.old=new")


def _split_tbl_side(side: str, spec: str) -> tuple[str | None, str]:
    if side.count(".") > 1:
        raise ValueError(f"Invalid --rename-table '{spec}': expected [schema.]old=[schema.]new")
    sch, tbl = side.split(".", 1) if "." in side else (None, side)
    if sch is not None and not sch.strip():
        raise ValueError(f"Invalid --rename-table '{spec}': empty schema")
    clean_tbl = tbl.strip()
    if not clean_tbl:
        raise ValueError(f"Invalid --rename-table '{spec}': expected [schema.]old=[schema.]new")
    return (sch.strip() if sch is not None else None), clean_tbl


def _parse_tbl_rename_spec(spec: str) -> tuple[str | None, str, str]:
    if "=" not in spec:
        raise ValueError(f"Invalid --rename-table '{spec}': expected [schema.]old=[schema.]new")
    lhs, rhs = spec.split("=", 1)
    l_sch, lt = _split_tbl_side(lhs, spec)
    r_sch, rt = _split_tbl_side(rhs, spec)
    if l_sch is not None and r_sch is not None and l_sch != r_sch:
        raise ValueError(f"Invalid --rename-table '{spec}': cross-schema rename is not supported")
    return (l_sch or r_sch), lt, rt


def _matches_col_table(op_table: str, sp_sch: str | None, sp_tbl: str, schema: str) -> bool:
    if sp_sch is None:
        return op_table.split(".", 1)[-1] == sp_tbl
    return op_table == f"{sp_sch}.{sp_tbl}" or (sp_sch == schema and op_table == sp_tbl)


def _apply_col_rename_spec(
    ops: Sequence[PlanOp],
    spec: tuple[str, str | None, str, str, str],
    schema: str,
    consumed: set[int],
) -> RenameColumn | None:
    _, sp_sch, sp_tbl, sp_old, sp_new = spec
    drop_i = next(
        (
            i
            for i, op in enumerate(ops)
            if i not in consumed
            and isinstance(op, DropColumn)
            and op.column == sp_old
            and _matches_col_table(op.table, sp_sch, sp_tbl, schema)
        ),
        None,
    )
    add_i = next(
        (
            i
            for i, op in enumerate(ops)
            if i not in consumed
            and isinstance(op, AddColumn)
            and op.column.name == sp_new
            and _matches_col_table(op.table, sp_sch, sp_tbl, schema)
        ),
        None,
    )
    if drop_i is None or add_i is None:
        return None
    consumed.update((drop_i, add_i))
    return RenameColumn(table=sp_tbl, schema=sp_sch, old_name=sp_old, new_name=sp_new)


def _matches_drop_table(op: DropTable, sp_sch: str | None, sp_old: str, schema: str) -> bool:
    if op.table.split(".", 1)[-1] != sp_old:
        return False
    if sp_sch is None:
        return True
    return (
        op.schema == sp_sch
        or op.table == f"{sp_sch}.{sp_old}"
        or (op.schema is None and "." not in op.table and sp_sch == schema)
    )


def _apply_tbl_rename_spec(
    ops: Sequence[PlanOp],
    spec: tuple[str, str | None, str, str],
    schema: str,
    consumed: set[int],
) -> RenameTable | None:
    _, sp_sch, sp_old, sp_new = spec
    drop_i = next(
        (
            i
            for i, op in enumerate(ops)
            if i not in consumed
            and isinstance(op, DropTable)
            and _matches_drop_table(op, sp_sch, sp_old, schema)
        ),
        None,
    )
    create_i = next(
        (
            i
            for i, op in enumerate(ops)
            if i not in consumed
            and isinstance(op, CreateTable)
            and op.table.name == sp_new
            and (sp_sch is None or (op.table.schema or schema) == sp_sch)
        ),
        None,
    )
    if drop_i is None or create_i is None:
        return None
    consumed.update((drop_i, create_i))
    drop_op = ops[drop_i]
    create_op = ops[create_i]
    drop_sch = drop_op.schema if isinstance(drop_op, DropTable) else None
    create_sch = create_op.table.schema if isinstance(create_op, CreateTable) else None
    return RenameTable(old_name=sp_old, new_name=sp_new, schema=sp_sch or drop_sch or create_sch)


def _normalize_col_rename_specs(
    renames: Sequence[str | tuple[str, str, str]],
) -> list[tuple[str, str | None, str, str, str]]:
    col_specs: list[tuple[str, str | None, str, str, str]] = []
    for item in renames:
        if isinstance(item, tuple) and len(item) == 3:
            t, o, n = item
            sch, bare = t.split(".", 1) if "." in t else (None, t)
            col_specs.append((f"{t}.{o}={n}", sch, bare, o, n))
        else:
            raw = str(item)
            sch, bare, o, n = _parse_col_rename_spec(raw)
            col_specs.append((raw, sch, bare, o, n))
    return col_specs


def apply_rename_overrides(
    ops: Sequence[PlanOp],
    renames: Sequence[str | tuple[str, str, str]] = (),
    *,
    schema: str = "public",
    current: SchemaSnapshot | None = None,
    rename_tables: Sequence[str] = (),
) -> tuple[PlanOp, ...]:
    """Replace matching Drop/Add pairs with `RenameColumn` / `RenameTable` and re-order ops."""
    if not renames and not rename_tables:
        return tuple(ops)

    col_specs = _normalize_col_rename_specs(renames)
    tbl_specs = [(s, *_parse_tbl_rename_spec(s)) for s in rename_tables]
    consumed: set[int] = set()
    emitted: list[PlanOp] = []
    unmatched: list[str] = []

    for cspec in col_specs:
        renamed_col = _apply_col_rename_spec(ops, cspec, schema, consumed)
        if renamed_col is not None:
            emitted.append(renamed_col)
        else:
            unmatched.append(f"--rename '{cspec[0]}'")
    for tspec in tbl_specs:
        renamed_tbl = _apply_tbl_rename_spec(ops, tspec, schema, consumed)
        if renamed_tbl is not None:
            emitted.append(renamed_tbl)
        else:
            unmatched.append(f"--rename-table '{tspec[0]}'")
    if unmatched:
        raise ValueError(f"Rename override(s) matched no Drop/Add pair: {', '.join(unmatched)}")

    remaining = [op for i, op in enumerate(ops) if i not in consumed]
    remaining.extend(emitted)
    return tuple(order_ops_by_dependencies(remaining, schema=schema, current=current))

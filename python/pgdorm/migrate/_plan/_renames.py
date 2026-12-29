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
    return bool(c_cols) and (len(d_cols & c_cols) / len(d_cols | c_cols)) >= 0.5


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
    return [
        f"  - {old_lbl} -> {nl} (try: --rename-table {old_lbl}={nl})"
        for c_sch, c_name, c_tbl in created_tbls
        if c_sch == d_sch and _table_jaccard_match(d_cols, c_tbl)
        for nl in (f"{c_sch}.{c_name}" if multi else c_name,)
    ]


def _find_table_hints(ops: Sequence[PlanOp], current: SchemaSnapshot | None) -> list[str]:
    if current is None:
        return []
    cur_map = {
        (tbl.schema or (k.split(".", 1)[0] if "." in k else current.schema), tbl.name): tbl
        for k, tbl in current.tables.items()
    }
    dropped_tbls, created_tbls = _collect_drop_create_tables(ops, current, cur_map)
    multi = len({s for s, _ in cur_map} | {s for s, _, _ in created_tbls}) > 1
    return [
        h
        for d_sch, d_name, d_tbl in dropped_tbls
        for h in _hints_for_dropped_table(d_sch, d_name, d_tbl, created_tbls, multi=multi)
    ]


def _col_type_lookup(current: SchemaSnapshot | None, table_ref: str, col_name: str) -> str | None:
    if current is None:
        return None
    bare = table_ref.split(".", 1)[-1]
    tbl = current.tables.get(table_ref) or current.tables.get(bare)
    if tbl is None:
        tbl = next((t for t in current.tables.values() if t.name == bare), None)
    col = tbl.column_map().get(col_name) if tbl is not None else None
    return col.pg_type if col is not None else None


def _rank_table_col_pairs(
    tbl: str, dropped: list[str], added: list[ColumnSnapshot], current: SchemaSnapshot | None
) -> list[tuple[int, str, str, str]]:
    return [
        (rank, tbl, d_col, a_col.name)
        for d_col in dropped
        for old_ty in (_col_type_lookup(current, tbl, d_col),)
        for a_col in added
        if (rank := _type_compat_rank(old_ty, a_col.pg_type)) is not None
    ]


def _find_column_hints(ops: Sequence[PlanOp], current: SchemaSnapshot | None) -> list[str]:
    drops_by_tbl: dict[str, list[str]] = {}
    adds_by_tbl: dict[str, list[ColumnSnapshot]] = {}
    for op in ops:
        if isinstance(op, DropColumn):
            drops_by_tbl.setdefault(op.table, []).append(op.column)
        elif isinstance(op, AddColumn):
            adds_by_tbl.setdefault(op.table, []).append(op.column)
    ranked = sorted(
        pair
        for tbl, dropped in drops_by_tbl.items()
        if (added := adds_by_tbl.get(tbl))
        for pair in _rank_table_col_pairs(tbl, dropped, added, current)
    )
    return [
        f"  - {tbl}.{old_c} -> {tbl}.{new_c} (try: --rename {tbl}.{old_c}={new_c})"
        for _, tbl, old_c, new_c in ranked
    ]


def format_rename_hints(ops: Sequence[PlanOp], *, current: SchemaSnapshot | None = None) -> str:
    """Format potential table and column rename hints from Drop/Add pairs in `ops`."""
    lines = [*_find_table_hints(ops, current), *_find_column_hints(ops, current)]
    return ("Potential rename(s) detected:\n" + "\n".join(lines)) if lines else ""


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


def _op_schema_prefix(op_table: str) -> str | None:
    return op_table.split(".", 1)[0] if "." in op_table else None


def _pick_same_schema_pair(
    drops: list[tuple[int, str | None]],
    adds: list[tuple[int, str | None]],
    consumed: set[int],
    label: str,
    qual_hint: str,
    default_schema: str,
) -> tuple[str | None] | None:
    by_sch = {(sch or default_schema): (i, sch) for i, sch in adds}
    pairs = [
        (di, by_sch[eff][0], dsch or by_sch[eff][1])
        for di, dsch in drops
        if (eff := dsch or default_schema) in by_sch
    ]
    if len(pairs) > 1:
        found = ", ".join(sorted({sch or default_schema for _, _, sch in pairs}))
        raise ValueError(
            f"Ambiguous {label}: matched in multiple schemas ({found}); qualify as {qual_hint}"
        )
    if not pairs:
        return None
    drop_i, add_i, op_sch = pairs[0]
    consumed.update((drop_i, add_i))
    return (op_sch,)


def _apply_col_rename_spec(
    ops: Sequence[PlanOp],
    spec: tuple[str, str | None, str, str, str],
    schema: str,
    consumed: set[int],
) -> RenameColumn | None:
    raw, sp_sch, sp_tbl, sp_old, sp_new = spec
    drops = [
        (i, _op_schema_prefix(op.table))
        for i, op in enumerate(ops)
        if i not in consumed
        and isinstance(op, DropColumn)
        and op.column == sp_old
        and _matches_col_table(op.table, sp_sch, sp_tbl, schema)
    ]
    adds = [
        (i, _op_schema_prefix(op.table))
        for i, op in enumerate(ops)
        if i not in consumed
        and isinstance(op, AddColumn)
        and op.column.name == sp_new
        and _matches_col_table(op.table, sp_sch, sp_tbl, schema)
    ]
    hit = _pick_same_schema_pair(
        drops, adds, consumed, f"--rename '{raw}'", f"<schema>.{sp_tbl}.{sp_old}={sp_new}", schema
    )
    if hit is None:
        return None
    return RenameColumn(table=sp_tbl, schema=sp_sch or hit[0], old_name=sp_old, new_name=sp_new)


def _matches_drop_table(op: DropTable, sp_sch: str | None, sp_old: str, schema: str) -> bool:
    if op.table.split(".", 1)[-1] != sp_old:
        return False
    return sp_sch is None or (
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
    raw, sp_sch, sp_old, sp_new = spec
    drops = [
        (i, op.schema or _op_schema_prefix(op.table))
        for i, op in enumerate(ops)
        if i not in consumed
        and isinstance(op, DropTable)
        and _matches_drop_table(op, sp_sch, sp_old, schema)
    ]
    adds = [
        (i, op.table.schema)
        for i, op in enumerate(ops)
        if i not in consumed
        and isinstance(op, CreateTable)
        and op.table.name == sp_new
        and (sp_sch is None or (op.table.schema or schema) == sp_sch)
    ]
    hit = _pick_same_schema_pair(
        drops, adds, consumed, f"--rename-table '{raw}'", f"<schema>.{sp_old}={sp_new}", schema
    )
    if hit is None:
        return None
    return RenameTable(old_name=sp_old, new_name=sp_new, schema=sp_sch or hit[0])


def _normalize_col_rename_specs(
    renames: Sequence[str | tuple[str, str, str]],
) -> list[tuple[str, str | None, str, str, str]]:
    out: list[tuple[str, str | None, str, str, str]] = []
    for item in renames:
        if isinstance(item, tuple) and len(item) == 3:
            t, o, n = item
            sch, bare = t.split(".", 1) if "." in t else (None, t)
            out.append((f"{t}.{o}={n}", sch, bare, o, n))
        else:
            raw = str(item)
            out.append((raw, *_parse_col_rename_spec(raw)))
    return out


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
    consumed: set[int] = set()
    emitted: list[PlanOp] = []
    unmatched: list[str] = []
    for cspec in _normalize_col_rename_specs(renames):
        if (rc := _apply_col_rename_spec(ops, cspec, schema, consumed)) is not None:
            emitted.append(rc)
        else:
            unmatched.append(f"--rename '{cspec[0]}'")
    for tspec in [(s, *_parse_tbl_rename_spec(s)) for s in rename_tables]:
        if (rt := _apply_tbl_rename_spec(ops, tspec, schema, consumed)) is not None:
            emitted.append(rt)
        else:
            unmatched.append(f"--rename-table '{tspec[0]}'")
    if unmatched:
        raise ValueError(f"Rename override(s) matched no Drop/Add pair: {', '.join(unmatched)}")
    remaining = [op for i, op in enumerate(ops) if i not in consumed] + emitted
    return tuple(order_ops_by_dependencies(remaining, schema=schema, current=current))

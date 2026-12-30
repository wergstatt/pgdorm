"""Type-aware column & Jaccard table rename hints and `--rename` / `--rename-table` rewriters."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    MigrationError,
    SchemaSnapshot,
    TableSnapshot,
    normalize_pg_type,
)
from pgdorm.migrate._plan._diff import diff_snapshots
from pgdorm.migrate._plan._op_base import PlanOp, is_safe_type_widening, resolve_op_target
from pgdorm.migrate._plan._ops_columns import AddColumn, DropColumn, RenameColumn
from pgdorm.migrate._plan._ops_table import CreateTable, DropTable, RenameTable
from pgdorm.migrate._plan._order import order_ops_by_dependencies
from pgdorm.migrate._plan._replay import replay_migrations_to_snapshot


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


def _has_new_model_collision_in_ops(
    ops: Sequence[PlanOp],
    spec: tuple[str, str | None, str, str],
    schema: str,
    current: SchemaSnapshot | None,
) -> bool:
    if current is None:
        return False
    _, sp_sch, sp_old, sp_new = spec
    cur_map = _snap_table_map(current)
    has_old_in_cur = any(
        (sp_sch is None or sch == sp_sch) and name == sp_old for sch, name in cur_map
    )
    has_drop_old = any(
        isinstance(op, DropTable) and _matches_drop_table(op, sp_sch, sp_old, schema) for op in ops
    )
    has_create_new = any(
        isinstance(op, CreateTable)
        and op.table.name == sp_new
        and (sp_sch is None or (op.table.schema or schema) == sp_sch)
        for op in ops
    )
    return has_old_in_cur and not has_drop_old and has_create_new


def _rename_table_collision_msg(raw: str, sp_old: str, sp_new: str) -> str:
    return (
        f"Cannot apply --rename-table '{raw}': table '{sp_old}' still exists in the target models "
        f"(a new model took over the old table name '{sp_old}'), so no DropTable('{sp_old}') was "
        f"planned. Split this into two migrations: first rename '{sp_old}' to '{sp_new}', then "
        f"introduce the new '{sp_old}' table."
    )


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
        elif _has_new_model_collision_in_ops(ops, tspec, schema, current):
            raise ValueError(_rename_table_collision_msg(tspec[0], tspec[2], tspec[3]))
        else:
            unmatched.append(f"--rename-table '{tspec[0]}'")
    if unmatched:
        raise ValueError(f"Rename override(s) matched no Drop/Add pair: {', '.join(unmatched)}")
    remaining = [op for i, op in enumerate(ops) if i not in consumed] + emitted
    return tuple(order_ops_by_dependencies(remaining, schema=schema, current=current))


@dataclass(frozen=True, kw_only=True, slots=True)
class _OpBundle:
    ops: tuple[PlanOp, ...]


def _replay_ops_on_snapshot(base: SchemaSnapshot, ops: Sequence[PlanOp]) -> SchemaSnapshot:
    if not ops:
        return base
    return replay_migrations_to_snapshot(
        (_OpBundle(ops=tuple(ops)),),
        schema=base.schema,
        schemas=base.schemas or None,
        base_snapshot=base,
    )


def _snap_table_map(snap: SchemaSnapshot) -> dict[tuple[str, str], TableSnapshot]:
    return {
        (tbl.schema or (k.split(".", 1)[0] if "." in k else snap.schema), tbl.name): tbl
        for k, tbl in snap.tables.items()
    }


def _has_snapshot_rename_collision(
    cur_map: Mapping[tuple[str, str], TableSnapshot],
    des_map: Mapping[tuple[str, str], TableSnapshot],
    all_schemas: Sequence[str],
    sp_sch: str | None,
    sp_old: str,
    sp_new: str,
) -> bool:
    return any(
        (sp_sch is None or sch == sp_sch)
        and (sch, sp_old) in cur_map
        and (sch, sp_old) in des_map
        and (sch, sp_new) in des_map
        and (sch, sp_new) not in cur_map
        for sch in all_schemas
    )


def _resolve_table_rename_ops(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    rename_tables: Sequence[str],
) -> tuple[list[RenameTable], dict[tuple[str, str], str]]:
    cur_map = _snap_table_map(current)
    des_map = _snap_table_map(desired)
    multi = len({s for s, _ in cur_map} | {s for s, _ in des_map}) > 1
    all_schemas = sorted({s for s, _ in cur_map} | {s for s, _ in des_map})
    ops: list[RenameTable] = []
    rename_map: dict[tuple[str, str], str] = {}
    unmatched: list[str] = []
    for raw in rename_tables:
        sp_sch, sp_old, sp_new = _parse_tbl_rename_spec(raw)
        cands = [
            sch
            for sch in all_schemas
            if (sp_sch is None or sch == sp_sch)
            and (sch, sp_old) in cur_map
            and (sch, sp_old) not in des_map
            and (sch, sp_new) in des_map
            and (sch, sp_new) not in cur_map
        ]
        if len(cands) > 1:
            found = ", ".join(cands)
            raise ValueError(
                f"Ambiguous --rename-table '{raw}': matched in multiple schemas ({found}); "
                f"qualify as <schema>.{sp_old}={sp_new}"
            )
        if not cands:
            if _has_snapshot_rename_collision(
                cur_map, des_map, all_schemas, sp_sch, sp_old, sp_new
            ):
                raise ValueError(_rename_table_collision_msg(raw, sp_old, sp_new))
            unmatched.append(f"--rename-table '{raw}'")
            continue
        sch = cands[0]
        eff_sch = sch if (multi or sp_sch is not None or sch != current.schema) else None
        ops.append(RenameTable(old_name=sp_old, new_name=sp_new, schema=eff_sch))
        rename_map[(sch, sp_old)] = sp_new
    if unmatched:
        raise ValueError(f"Rename override(s) matched no Drop/Add pair: {', '.join(unmatched)}")
    return ops, rename_map


def _remap_col_spec_table(
    spec: tuple[str, str | None, str, str, str],
    rename_map: dict[tuple[str, str], str],
    default_schema: str,
) -> tuple[str, str | None, str, str, str]:
    raw, sp_sch, sp_tbl, sp_old, sp_new = spec
    if sp_sch is not None:
        mapped = rename_map.get((sp_sch, sp_tbl))
        return (raw, sp_sch, mapped or sp_tbl, sp_old, sp_new)
    hits = [new_t for (s, old_t), new_t in rename_map.items() if old_t == sp_tbl]
    if len(hits) == 1:
        return (raw, sp_sch, hits[0], sp_old, sp_new)
    mapped_def = rename_map.get((default_schema, sp_tbl))
    return (raw, sp_sch, mapped_def or sp_tbl, sp_old, sp_new)


def _mark_matching_user_col_spec(
    user_specs: list[tuple[str, str | None, str, str, str]],
    satisfied: set[int],
    *,
    sch: str,
    tbl: str,
    old_col: str,
    new_col: str,
    default_schema: str,
) -> None:
    for idx, (_, sp_sch, sp_tbl, sp_old, sp_new) in enumerate(user_specs):
        if (
            idx not in satisfied
            and sp_tbl == tbl
            and sp_old == old_col
            and sp_new == new_col
            and (sp_sch is None or sp_sch == sch or (sp_sch == default_schema and sch == sp_sch))
        ):
            satisfied.add(idx)


def _has_fk_to_table(
    tbl: TableSnapshot,
    col_name: str,
    *,
    target_schema: str,
    target_table: str,
    default_schema: str,
) -> bool:
    return any(
        fk.columns == (col_name,)
        and fk.ref_table == target_table
        and (fk.ref_schema or tbl.schema or default_schema) == target_schema
        for fk in tbl.foreign_keys
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class _AutoRenameCtx:
    staged_map: dict[tuple[str, str], TableSnapshot]
    des_map: dict[tuple[str, str], TableSnapshot]
    staged_schema: str
    desired_schema: str
    multi: bool
    user_specs: list[tuple[str, str | None, str, str, str]]
    satisfied: set[int]


def _auto_pk_rename(
    ctx: _AutoRenameCtx, sch: str, old_name: str, new_name: str
) -> RenameColumn | None:
    old_id, new_id = f"{old_name}_id", f"{new_name}_id"
    cur_t, des_t = ctx.staged_map.get((sch, new_name)), ctx.des_map.get((sch, new_name))
    if (
        cur_t is None
        or des_t is None
        or old_id not in cur_t.primary_key_columns
        or new_id not in des_t.primary_key_columns
        or old_id in des_t.column_map()
        or new_id in cur_t.column_map()
    ):
        return None
    _mark_matching_user_col_spec(
        ctx.user_specs,
        ctx.satisfied,
        sch=sch,
        tbl=new_name,
        old_col=old_id,
        new_col=new_id,
        default_schema=ctx.staged_schema,
    )
    eff_sch = sch if (ctx.multi or sch != ctx.staged_schema) else None
    return RenameColumn(table=new_name, schema=eff_sch, old_name=old_id, new_name=new_id)


def _fk_rename_matches(
    ctx: _AutoRenameCtx,
    o_cur: TableSnapshot,
    o_des: TableSnapshot,
    *,
    old_id: str,
    new_id: str,
    target_schema: str,
    target_table: str,
) -> bool:
    return (
        old_id not in o_des.column_map()
        and new_id in o_des.column_map()
        and new_id not in o_cur.column_map()
        and _has_fk_to_table(
            o_cur,
            old_id,
            target_schema=target_schema,
            target_table=target_table,
            default_schema=ctx.staged_schema,
        )
        and _has_fk_to_table(
            o_des,
            new_id,
            target_schema=target_schema,
            target_table=target_table,
            default_schema=ctx.desired_schema,
        )
    )


def _auto_fk_renames(
    ctx: _AutoRenameCtx, sch: str, old_name: str, new_name: str
) -> list[RenameColumn]:
    old_id, new_id = f"{old_name}_id", f"{new_name}_id"
    out: list[RenameColumn] = []
    for (o_sch, o_name), o_cur in ctx.staged_map.items():
        if (o_sch, o_name) == (sch, new_name) or (o_sch, o_name) not in ctx.des_map:
            continue
        o_des = ctx.des_map[(o_sch, o_name)]
        if not _fk_rename_matches(
            ctx,
            o_cur,
            o_des,
            old_id=old_id,
            new_id=new_id,
            target_schema=sch,
            target_table=new_name,
        ):
            continue
        _mark_matching_user_col_spec(
            ctx.user_specs,
            ctx.satisfied,
            sch=o_sch,
            tbl=o_name,
            old_col=old_id,
            new_col=new_id,
            default_schema=ctx.staged_schema,
        )
        o_eff = o_sch if (ctx.multi or o_sch != ctx.staged_schema) else None
        out.append(RenameColumn(table=o_name, schema=o_eff, old_name=old_id, new_name=new_id))
    return out


def _collect_auto_id_renames(
    staged: SchemaSnapshot,
    desired: SchemaSnapshot,
    rename_map: dict[tuple[str, str], str],
    user_specs: list[tuple[str, str | None, str, str, str]],
) -> tuple[list[RenameColumn], set[int]]:
    staged_map = _snap_table_map(staged)
    des_map = _snap_table_map(desired)
    ctx = _AutoRenameCtx(
        staged_map=staged_map,
        des_map=des_map,
        staged_schema=staged.schema,
        desired_schema=desired.schema,
        multi=len({s for s, _ in staged_map} | {s for s, _ in des_map}) > 1,
        user_specs=user_specs,
        satisfied=set(),
    )
    auto_ops: list[RenameColumn] = []
    for (sch, old_name), new_name in rename_map.items():
        if (pk_op := _auto_pk_rename(ctx, sch, old_name, new_name)) is not None:
            auto_ops.append(pk_op)
        auto_ops.extend(_auto_fk_renames(ctx, sch, old_name, new_name))
    return auto_ops, ctx.satisfied


def _resolve_user_col_renames_on_snapshot(
    staged: SchemaSnapshot,
    desired: SchemaSnapshot,
    user_specs: list[tuple[str, str | None, str, str, str]],
    satisfied: set[int],
) -> list[RenameColumn]:
    staged_map = _snap_table_map(staged)
    des_map = _snap_table_map(desired)
    multi = len({s for s, _ in staged_map} | {s for s, _ in des_map}) > 1
    out: list[RenameColumn] = []
    unmatched: list[str] = []
    for idx, (raw, sp_sch, sp_tbl, sp_old, sp_new) in enumerate(user_specs):
        if idx in satisfied:
            continue
        cands = [
            sch
            for (sch, tname), cur_t in staged_map.items()
            if tname == sp_tbl
            and (sp_sch is None or sch == sp_sch)
            and (sch, tname) in des_map
            and sp_old in cur_t.column_map()
            and sp_old not in des_map[(sch, tname)].column_map()
            and sp_new in des_map[(sch, tname)].column_map()
            and sp_new not in cur_t.column_map()
        ]
        if len(cands) > 1:
            found = ", ".join(sorted(cands))
            raise ValueError(
                f"Ambiguous --rename '{raw}': matched in multiple schemas ({found}); "
                f"qualify as <schema>.{sp_tbl}.{sp_old}={sp_new}"
            )
        if not cands:
            unmatched.append(f"--rename '{raw}'")
            continue
        sch = cands[0]
        eff_sch = sch if (multi or sp_sch is not None or sch != staged.schema) else None
        out.append(RenameColumn(table=sp_tbl, schema=eff_sch, old_name=sp_old, new_name=sp_new))
    if unmatched:
        raise ValueError(f"Rename override(s) matched no Drop/Add pair: {', '.join(unmatched)}")
    return out


def diff_snapshots_with_renames(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    *,
    canonical_desired: SchemaSnapshot | None = None,
    renames: Sequence[str | tuple[str, str, str]] = (),
    rename_tables: Sequence[str] = (),
    extension_schemas: Mapping[str, str] | None = None,
) -> tuple[PlanOp, ...]:
    """Apply table and column renames onto `current` first, then diff against `desired`."""
    if not rename_tables:
        ops = diff_snapshots(
            current,
            desired,
            canonical_desired=canonical_desired,
            extension_schemas=extension_schemas,
        )
        return (
            apply_rename_overrides(ops, renames=renames, schema=current.schema, current=current)
            if renames
            else ops
        )

    tbl_ops, rename_map = _resolve_table_rename_ops(current, desired, rename_tables)
    staged = _replay_ops_on_snapshot(current, tbl_ops)
    user_specs = [
        _remap_col_spec_table(spec, rename_map, current.schema)
        for spec in _normalize_col_rename_specs(renames)
    ]
    auto_col_ops, satisfied = _collect_auto_id_renames(staged, desired, rename_map, user_specs)
    staged = _replay_ops_on_snapshot(staged, auto_col_ops)
    user_col_ops = _resolve_user_col_renames_on_snapshot(staged, desired, user_specs, satisfied)
    staged = _replay_ops_on_snapshot(staged, user_col_ops)
    post_ops = diff_snapshots(
        staged,
        desired,
        canonical_desired=canonical_desired,
        extension_schemas=extension_schemas,
    )
    return (*tbl_ops, *auto_col_ops, *user_col_ops, *post_ops)


def verify_ops_reach_target(
    current: SchemaSnapshot,
    desired: SchemaSnapshot,
    ops: Sequence[PlanOp],
    *,
    canonical_desired: SchemaSnapshot | None = None,
) -> None:
    """Verify replaying `ops` onto `current` converges cleanly to `desired`."""
    replayed = _replay_ops_on_snapshot(current, ops)
    leftover = diff_snapshots(replayed, desired, canonical_desired=canonical_desired)
    if leftover:
        summary = ", ".join(op.op_kind for op in leftover[:5])
        raise MigrationError(
            f"Rendered migration does not reach target schema "
            f"({len(leftover)} unreached operation(s): {summary})"
        )

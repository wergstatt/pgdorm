"""SQL `json_build_object` / STI / secret-redaction helpers for `JsonMode.SERVER`."""

from collections.abc import Mapping, Sequence

from pgdorm.model import (
    AliasedExpr,
    CastNode,
    ColBase,
    ColNode,
    LitNode,
    Table,
    TableInfo,
    TypeTable,
)
from pgdorm.query._ast import (
    Delete,
    Insert,
    InsertFromSelect,
    InsertMany,
    Merge,
    Returning,
    Select,
    Update,
    UpdateMany,
    WithQuery,
    WriteWithQuery,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import (
    FlatIntoTarget,
    MergeActionRef,
    NestedIncludeSlot,
    NestedIntoPlan,
    NewRef,
    OldRef,
    extract_row_model_field_specs,
    is_pydantic_row_model,
    quote_ident,
)
from pgdorm.query._compile._compile_json_types import (
    col_needs_server_json_fmt,
    format_server_json_col,
    format_server_json_pg_type,
    pg_type_needs_server_json_fmt,
)

_PG_MAX_JSON_PAIRS = 50


def sql_str_lit(text: str) -> str:
    """Escape a Python string as a single-quoted PostgreSQL string literal."""
    return "'" + text.replace("'", "''") + "'"


def _format_disc_literal(val: object) -> str:
    if isinstance(val, int) and not isinstance(val, bool):
        return str(int(val))
    return sql_str_lit(str(val))


def build_json_object_sql(pairs: Sequence[tuple[str, str]]) -> str:
    """Emit `json_build_object(...)`, auto-chunking via `jsonb_build_object` above 50 pairs."""
    if len(pairs) <= _PG_MAX_JSON_PAIRS:
        args = ", ".join(f"{sql_str_lit(k)}, {v}" for k, v in pairs)
        return f"json_build_object({args})"
    chunks: list[str] = []
    for i in range(0, len(pairs), _PG_MAX_JSON_PAIRS):
        chunk = pairs[i : i + _PG_MAX_JSON_PAIRS]
        args = ", ".join(f"{sql_str_lit(k)}, {v}" for k, v in chunk)
        chunks.append(f"jsonb_build_object({args})")
    return f"({' || '.join(chunks)})::json"


def redact_col_expr(ref_sql: str, col: ColBase | None, *, include_secrets: bool) -> str:
    """Emit SQL redaction and canonical JSON formatting for a projected column."""
    return format_server_json_col(ref_sql, col, include_secrets=include_secrets)


def model_json_key_map(model_cls: type[object]) -> dict[str, str]:
    """Map SQL column alias/validation_alias keys to Python output field names for Pydantic DTOs."""
    if not is_pydantic_row_model(model_cls):
        return {}
    out: dict[str, str] = {}
    for fspec in extract_row_model_field_specs(model_cls):
        for cand in fspec.candidates:
            if cand != fspec.py_name:
                out[cand] = fspec.py_name
    return out


def _own_sti_variants(tbl: type[object]) -> Mapping[object, type[object]]:
    raw = tbl.__dict__.get("__pg_variants__")
    return raw if isinstance(raw, Mapping) else {}


def table_has_secrets_or_sti(tbl: type[object], *, include_secrets: bool) -> bool:
    """Return True if a Table needs explicit JSON columns (STI, lock, secrets, or formatting)."""
    if _own_sti_variants(tbl):
        return True
    meta = TableInfo.try_of(tbl)
    if meta is None:
        return False
    if meta.optimistic_lock:
        return True
    for col in meta.columns.values():
        if (not include_secrets and col.secret) or col_needs_server_json_fmt(col):
            return True
    return False


def _find_disc_col_name(tbl: type[object]) -> str | None:
    meta = TableInfo.of(tbl)
    for cname, col in meta.columns.items():
        if col.is_discriminator:
            return cname
    return None


def _render_concrete_table_obj(
    tbl: type[object],
    col_ref_map: Mapping[str, str],
    *,
    include_secrets: bool,
) -> str:
    meta = TableInfo.try_of(tbl)
    pg_cols = meta.columns if meta is not None else {}
    pairs = [
        (
            cname,
            redact_col_expr(
                col_ref_map[cname], pg_cols.get(cname), include_secrets=include_secrets
            ),
        )
        for cname in pg_cols
        if cname in col_ref_map
    ]
    return build_json_object_sql(pairs)


def render_table_json_obj(
    tbl: type[object],
    col_ref_map: Mapping[str, str],
    *,
    include_secrets: bool,
) -> str:
    """Render a `Table`, STI variant `CASE`, or `TypeTable` PK as a SQL JSON expression."""
    if isinstance(tbl, type) and issubclass(tbl, TypeTable):
        pk_cols = tbl.__pg_meta__.pk_order
        pk_name = pk_cols[0] if pk_cols and pk_cols[0] in col_ref_map else next(iter(col_ref_map))
        return col_ref_map[pk_name]
    variants = _own_sti_variants(tbl)
    disc_name = _find_disc_col_name(tbl) if variants else None
    if variants and disc_name is not None and disc_name in col_ref_map:
        branches = [
            f"WHEN {_format_disc_literal(k)} THEN "
            f"{_render_concrete_table_obj(vcls, col_ref_map, include_secrets=include_secrets)}"
            for k, vcls in variants.items()
        ]
        fallback = _render_concrete_table_obj(tbl, col_ref_map, include_secrets=include_secrets)
        return f"CASE {col_ref_map[disc_name]} {' '.join(branches)} ELSE {fallback} END"
    return _render_concrete_table_obj(tbl, col_ref_map, include_secrets=include_secrets)


def render_include_item_json(
    target_tbl: type[Table | TypeTable],
    target_alias: str,
    elem_cls: type[object],
    col_names: tuple[str, ...],
    *,
    include_secrets: bool,
) -> str:
    """Render one child item expression inside `json_agg(...)` for a `Select.include(...)`."""
    t_alias_q = quote_ident(target_alias)
    col_ref_map = {cn: f"{t_alias_q}.{quote_ident(cn)}" for cn in col_names}
    if isinstance(elem_cls, type) and issubclass(elem_cls, (Table, TypeTable)):
        return render_table_json_obj(elem_cls, col_ref_map, include_secrets=include_secrets)
    pg_cols = target_tbl.__pg_meta__.columns
    key_map = model_json_key_map(elem_cls)
    pairs = [
        (
            key_map.get(cn, cn),
            redact_col_expr(col_ref_map[cn], pg_cols.get(cn), include_secrets=include_secrets),
        )
        for cn in col_names
    ]
    return build_json_object_sql(pairs)


def render_packed_include_item_json(
    target_tbl: type[Table | TypeTable],
    rows_cte: str,
    slot: NestedIncludeSlot,
    child_json_map: Mapping[str, str],
    *,
    include_secrets: bool,
) -> str:
    """Render one node in a multi-level `Select.include(...)` CTE tree as SQL JSON."""
    cte_q = quote_ident(rows_cte)
    col_ref_map = {cn: f"{cte_q}._s{i}" for i, cn in enumerate(slot.col_names)}
    if isinstance(slot.elem_cls, type) and issubclass(slot.elem_cls, (Table, TypeTable)):
        return render_table_json_obj(slot.elem_cls, col_ref_map, include_secrets=include_secrets)
    pg_cols = target_tbl.__pg_meta__.columns
    key_map = model_json_key_map(slot.elem_cls)
    by_name: dict[str, str] = {
        cn: redact_col_expr(col_ref_map[cn], pg_cols.get(cn), include_secrets=include_secrets)
        for cn in slot.col_names
    }
    for child in slot.children:
        by_name[child.field_name] = child_json_map[child.field_name]
    order = slot.field_order or (*slot.col_names, *(c.field_name for c in slot.children))
    pairs = [(key_map.get(fn, fn), by_name[fn]) for fn in order if fn in by_name]
    return build_json_object_sql(pairs)


def _collect_plan_presence_indices(plan: NestedIntoPlan) -> tuple[int, ...]:
    if plan.presence_indices:
        return plan.presence_indices
    out: list[int] = []
    for _, child in plan.children:
        out.extend(_collect_plan_presence_indices(child))
    return tuple(out)


def _wrap_optional_null(obj_sql: str, base_cte: str, presence_indices: tuple[int, ...]) -> str:
    if not presence_indices:
        return obj_sql
    null_cond = " AND ".join(f"{base_cte}._c{i} IS NULL" for i in presence_indices)
    return f"CASE WHEN ({null_cond}) THEN NULL ELSE {obj_sql} END"


def render_nested_plan_json(
    plan: NestedIntoPlan,
    base_cte: str,
    inc_alias_map: Mapping[str, str],
    explicit_cols: tuple[object, ...],
    *,
    include_secrets: bool,
) -> str:
    """Recursively render a `NestedIntoPlan` tree as a SQL `json_build_object` expression."""
    if plan.is_table:
        col_ref_map = {sc.field_name: f"{base_cte}._c{sc.col_index}" for sc in plan.scalars}
        if issubclass(plan.model_cls, TypeTable):
            return render_table_json_obj(
                plan.model_cls, col_ref_map, include_secrets=include_secrets
            )
        obj_sql = render_table_json_obj(
            plan.model_cls, col_ref_map, include_secrets=include_secrets
        )
        return (
            _wrap_optional_null(obj_sql, base_cte, plan.presence_indices)
            if plan.optional
            else obj_sql
        )
    key_map = model_json_key_map(plan.model_cls)
    by_name: dict[str, str] = {}
    for sc in plan.scalars:
        src_col = explicit_cols[sc.col_index] if sc.col_index < len(explicit_cols) else None
        col_obj = src_col if isinstance(src_col, ColBase) else None
        by_name[sc.field_name] = redact_col_expr(
            f"{base_cte}._c{sc.col_index}", col_obj, include_secrets=include_secrets
        )
    for cname, child in plan.children:
        by_name[cname] = render_nested_plan_json(
            child, base_cte, inc_alias_map, explicit_cols, include_secrets=include_secrets
        )
    for inc in plan.includes:
        by_name[inc.field_name] = inc_alias_map[inc.alias]
    ordered_names = plan.field_order or tuple(by_name.keys())
    pairs = [(key_map.get(fn, fn), by_name[fn]) for fn in ordered_names if fn in by_name]
    obj_sql = build_json_object_sql(pairs)
    if plan.optional:
        return _wrap_optional_null(obj_sql, base_cte, _collect_plan_presence_indices(plan))
    return obj_sql


def _extract_flat_into_cls(into_target: object) -> type[object] | None:
    if into_target is None:
        return None
    if isinstance(into_target, FlatIntoTarget):
        return into_target.model_cls
    return into_target if isinstance(into_target, type) else None


def _select_source_table_map(sel: Select[object]) -> dict[str, type[Table | TypeTable]]:
    out: dict[str, type[Table | TypeTable]] = {}
    sources = [sel.source, *(j.target for j in sel.joins)]
    for src in sources:
        if src is not None and is_concrete_table(src):
            tbl = unwrap_table_cls(src)
            out[source_alias_name(src)] = tbl
            out[tbl.__pg_meta__.table] = tbl
    return out


def _resolve_proj_col(
    item: object,
    idx: int,
    src_tables: Mapping[str, type[Table | TypeTable]],
) -> tuple[str, ColBase | None, str | None]:
    if isinstance(item, AliasedExpr):
        col_obj: ColBase | None = None
        pg_type_hint: str | None = None
        if isinstance(item.node, ColNode) and item.node.table is not None:
            tbl = src_tables.get(item.node.table)
            if tbl is not None:
                col_obj = tbl.__pg_meta__.columns.get(item.node.name)
        elif isinstance(item.node, (LitNode, CastNode)) and item.node.pg_type:
            pg_type_hint = item.node.pg_type
        return item.name, col_obj, pg_type_hint
    if isinstance(item, ColBase):
        return item.name, item, None
    if isinstance(item, (OldRef, NewRef)):
        return item.name, item.col, None
    if isinstance(item, MergeActionRef):
        return item.name, None, None
    return f"col_{idx}", None, None


def _explicit_cols_flat_override(
    items: tuple[object, ...],
    key_map: Mapping[str, str],
    src_tables: Mapping[str, type[Table | TypeTable]],
    *,
    include_secrets: bool,
) -> str | None:
    needs_custom = bool(key_map)
    pairs: list[tuple[str, str]] = []
    for idx, item in enumerate(items):
        sql_name, col_obj, pg_type_hint = _resolve_proj_col(item, idx, src_tables)
        if (
            (not include_secrets and col_obj is not None and col_obj.secret)
            or col_needs_server_json_fmt(col_obj)
            or pg_type_needs_server_json_fmt(pg_type_hint)
        ):
            needs_custom = True
        out_key = key_map.get(sql_name, sql_name)
        ref = f"_pgdorm_j.{quote_ident(sql_name)}"
        val_sql = (
            redact_col_expr(ref, col_obj, include_secrets=include_secrets)
            if col_obj is not None
            else format_server_json_pg_type(ref, pg_type_hint)
        )
        pairs.append((out_key, val_sql))
    return build_json_object_sql(pairs) if needs_custom else None


def _returning_source_table_map(ret: Returning[object]) -> dict[str, type[Table | TypeTable]]:
    inner = ret.stmt
    if isinstance(inner, (Insert, InsertFromSelect, InsertMany, Update, UpdateMany, Delete, Merge)):
        tbl = inner.table
        return {tbl.__pg_meta__.table: tbl}
    return {}


def _returning_flat_override(ret: Returning[object], *, include_secrets: bool) -> str | None:
    into_cls = _extract_flat_into_cls(ret.into_target)
    key_map = model_json_key_map(into_cls) if into_cls is not None else {}
    if len(ret.returning_items) == 1 and is_concrete_table(ret.returning_items[0]):
        tbl = unwrap_table_cls(ret.returning_items[0])
        if table_has_secrets_or_sti(tbl, include_secrets=include_secrets):
            cols = tbl.__pg_meta__.columns
            ref_map = {c: f"_pgdorm_j.{quote_ident(c)}" for c in cols}
            return render_table_json_obj(tbl, ref_map, include_secrets=include_secrets)
        return None
    return _explicit_cols_flat_override(
        ret.returning_items,
        key_map,
        _returning_source_table_map(ret),
        include_secrets=include_secrets,
    )


def flat_obj_override(stmt_ast: object, *, include_secrets: bool) -> str | None:
    """Return custom `_pgdorm_j` JSON projection for STI, secret redaction, or DTO aliases."""
    if isinstance(stmt_ast, (WithQuery, WriteWithQuery)):
        return flat_obj_override(stmt_ast.query, include_secrets=include_secrets)
    if isinstance(stmt_ast, Returning):
        return _returning_flat_override(stmt_ast, include_secrets=include_secrets)
    if not isinstance(stmt_ast, Select):
        return None
    into_cls = _extract_flat_into_cls(stmt_ast.into_target)
    key_map = model_json_key_map(into_cls) if into_cls is not None else {}
    if stmt_ast.explicit_columns:
        return _explicit_cols_flat_override(
            stmt_ast.explicit_columns,
            key_map,
            _select_source_table_map(stmt_ast),
            include_secrets=include_secrets,
        )
    if stmt_ast.source is not None and is_concrete_table(stmt_ast.source):
        tbl = unwrap_table_cls(stmt_ast.source)
        if table_has_secrets_or_sti(tbl, include_secrets=include_secrets):
            cols = tbl.__pg_meta__.columns
            ref_map = {c: f"_pgdorm_j.{quote_ident(c)}" for c in cols}
            return render_table_json_obj(tbl, ref_map, include_secrets=include_secrets)
    return None

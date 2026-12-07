from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.migrate._assimilate._adoption import TableMapping
from pgdorm.migrate._assimilate._codegen_project import AssimilatedEnumInfo, ScaffoldProjection
from pgdorm.migrate._assimilate._codegen_types import (
    SERVER_MANAGED_DEFAULT,
    map_col_type_and_mods,
    render_default_arg,
    render_index_col,
    translate_pg_predicate,
)
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    FkSnapshot,
    IndexSnapshot,
    TableSnapshot,
    normalize_pg_type,
    normalize_sql_expr,
)

ON_DELETE_MAP: frozendict[str, str] = frozendict(
    {
        "NO ACTION": "no_action",
        "RESTRICT": "restrict",
        "CASCADE": "cascade",
        "SET NULL": "set_null",
        "SET DEFAULT": "set_default",
    }
)


@dataclass(frozen=True, kw_only=True, slots=True)
class ClassifiedFks:
    inline_by_col: Mapping[str, FkSnapshot]
    table_fks: tuple[FkSnapshot, ...]
    deferred_comments: tuple[str, ...]
    preserved_constraints: tuple[str, ...]
    fk_auto_index_cols: frozenset[tuple[str, ...]]


@dataclass(frozen=True, kw_only=True, slots=True)
class InlineColumnHints:
    unique_cols: frozenset[str]
    unique_nnd_cols: frozenset[str] = frozenset()
    index_cols: frozenset[str]


@dataclass(frozen=True, kw_only=True, slots=True)
class _TableRenderCtx:
    tbl: TableSnapshot
    target: str
    cls_name: str
    mapping: TableMapping
    multi_pk: bool
    has_temporal_pk: bool
    pk_cols: tuple[str, ...]
    demoted_pk: tuple[str, ...] | None
    classified: ClassifiedFks
    hints: InlineColumnHints
    proj: ScaffoldProjection
    imports: set[str]
    warnings: list[str]
    legacy_flag: list[bool]
    enum_info_by_type: Mapping[str, AssimilatedEnumInfo] = frozendict()
    tt_enum_by_target: Mapping[str, str] = frozendict()


def format_tuple_literal(items: Sequence[str]) -> str:
    joined = ", ".join(items)
    return f"({joined},)" if len(items) == 1 else f"({joined})"


def _can_inline_fk(
    tbl: TableSnapshot,
    fk: FkSnapshot,
    inline_by_col: Mapping[str, FkSnapshot],
) -> bool:
    if len(fk.columns) != 1 or fk.columns[0] in inline_by_col:
        return False
    c = tbl.column_map().get(fk.columns[0])
    return (
        c is not None
        and c.default_sql is None
        and c.generated_expr is None
        and not c.primary_key
        and not c.identity
    )


def _fk_target_key(
    fk: FkSnapshot,
    *,
    schema: str,
    cls_by_target: Mapping[str, str],
) -> str | None:
    ref_schema = fk.ref_schema or schema
    qual = f"{ref_schema}.{fk.ref_table}"
    if qual in cls_by_target:
        return qual
    if (not schema or ref_schema == schema) and fk.ref_table in cls_by_target:
        return fk.ref_table
    return None


def _preserved_fk_notice(
    fk: FkSnapshot,
    *,
    cls_name: str,
    schema: str,
    target: str,
    emitted_so_far: set[str],
    cls_by_target: Mapping[str, str],
) -> tuple[str, str] | None:
    cols_s = ", ".join(fk.ref_columns)
    ref_key = _fk_target_key(fk, schema=schema, cls_by_target=cls_by_target)
    if ref_key is None and (fk.ref_schema or schema) != schema:
        return (
            f"Table {cls_name} FK {fk.name!r} targets external schema "
            f"{fk.ref_schema!r}.{fk.ref_table!r}; preserved untouched in DB.",
            f"# Preserved external FK {fk.name!r}: {fk.columns} -> "
            f"{fk.ref_schema}.{fk.ref_table}({cols_s})",
        )
    eff_key = ref_key or fk.ref_table
    if eff_key not in emitted_so_far and eff_key != target:
        ref_lbl = cls_by_target.get(eff_key, fk.ref_table)
        return (
            f"Table {cls_name} FK {fk.name!r} closes an FK cycle to "
            f"{ref_lbl}; preserved untouched in DB.",
            f"# Preserved cycle FK {fk.name!r}: {fk.columns} -> {fk.ref_table}({cols_s})",
        )
    return None


def _fk_covered_by_pk_or_unique(tbl: TableSnapshot, cols: tuple[str, ...]) -> bool:
    n = len(cols)
    if tbl.pk_columns()[:n] == cols:
        return True
    return any(uq.columns[:n] == cols for uq in tbl.unique_constraints)


def classify_table_fks(
    tbl: TableSnapshot,
    *,
    target: str,
    cls_name: str,
    schema: str,
    emitted_so_far: set[str],
    cls_by_target: Mapping[str, str],
    warnings: list[str],
) -> ClassifiedFks:
    inline_by_col: dict[str, FkSnapshot] = {}
    table_fks: list[FkSnapshot] = []
    deferred_comments: list[str] = []
    preserved: list[str] = []
    auto_idx: set[tuple[str, ...]] = set()

    for fk in tbl.foreign_keys:
        notice = _preserved_fk_notice(
            fk,
            cls_name=cls_name,
            schema=schema,
            target=target,
            emitted_so_far=emitted_so_far,
            cls_by_target=cls_by_target,
        )
        if notice is not None:
            warnings.append(notice[0])
            deferred_comments.append(notice[1])
            preserved.append(fk.name)
            continue
        if _can_inline_fk(tbl, fk, inline_by_col):
            inline_by_col[fk.columns[0]] = fk
        else:
            table_fks.append(fk)
        if not _fk_covered_by_pk_or_unique(tbl, fk.columns):
            auto_idx.add(fk.columns)

    return ClassifiedFks(
        inline_by_col=inline_by_col,
        table_fks=tuple(table_fks),
        deferred_comments=tuple(deferred_comments),
        preserved_constraints=tuple(preserved),
        fk_auto_index_cols=frozenset(auto_idx),
    )


def _is_plain_fk_index(
    idx: IndexSnapshot,
    classified: ClassifiedFks,
    col_map: Mapping[str, ColumnSnapshot],
) -> bool:
    if (
        any(idx.exprs)
        or idx.columns not in classified.fk_auto_index_cols
        or idx.unique
        or any(idx.column_orders)
    ):
        return False
    if len(idx.columns) == 1:
        col = col_map.get(idx.columns[0])
        if col is not None and col.nullable:
            return (
                idx.where_sql is not None
                and idx.where_sql.lower() == f"{idx.columns[0].lower()} is not null"
            )
    return idx.where_sql is None


def _is_inlinable_plain_index(idx: IndexSnapshot) -> bool:
    return (
        len(idx.columns) == 1
        and not any(idx.exprs)
        and not idx.unique
        and not any(idx.column_orders)
        and idx.where_sql is None
        and (idx.using is None or idx.using.lower() == "btree")
        and idx.opclass is None
    )


def collect_inline_column_hints(
    tbl: TableSnapshot,
    *,
    is_tt: bool,
    multi_pk: bool,
    has_temporal_pk: bool,
    demoted_pk: tuple[str, ...] | None,
    classified: ClassifiedFks,
    enum_cols: frozenset[str],
) -> InlineColumnHints:
    """Identify single-column UNIQUE constraints and plain B-tree indexes to inline."""
    col_map = tbl.column_map()
    unique_eligible = {
        c.name
        for c in tbl.columns
        if c.generated_expr is None
        and not (c.primary_key and not multi_pk and not has_temporal_pk)
        and not (is_tt and c.name == "code")
    }
    plain_col_eligible = unique_eligible - set(classified.inline_by_col) - enum_cols

    unique_cols = {
        uq.columns[0]
        for uq in tbl.unique_constraints
        if len(uq.columns) == 1 and uq.columns[0] in unique_eligible
    }
    unique_nnd_cols = {
        uq.columns[0]
        for uq in tbl.unique_constraints
        if len(uq.columns) == 1 and uq.nulls_not_distinct and uq.columns[0] in unique_eligible
    }
    if demoted_pk is not None and len(demoted_pk) == 1 and demoted_pk[0] in unique_eligible:
        unique_cols.add(demoted_pk[0])
    index_cols = {
        idx.columns[0]
        for idx in tbl.indexes
        if not _is_plain_fk_index(idx, classified, col_map)
        and _is_inlinable_plain_index(idx)
        and idx.columns[0] in plain_col_eligible
    }
    return InlineColumnHints(
        unique_cols=frozenset(unique_cols),
        unique_nnd_cols=frozenset(unique_nnd_cols),
        index_cols=frozenset(index_cols),
    )


def _render_table_fk_constraint(
    fk: FkSnapshot, *, target: str, schema: str, cls_by_target: Mapping[str, str]
) -> str:
    lrefs_t = format_tuple_literal([f"cls.{c}" for c in fk.columns])
    ref_key = _fk_target_key(fk, schema=schema, cls_by_target=cls_by_target) or fk.ref_table
    ref_pfx = "cls" if ref_key == target else cls_by_target[ref_key]
    on_del = (ON_DELETE_MAP.get(fk.on_delete or "") or "no_action").upper()
    fk_parts = [
        lrefs_t,
        format_tuple_literal([f"{ref_pfx}.{c}" for c in fk.ref_columns]),
        f"on_delete=pg.enums.OnDelete.{on_del}",
    ]
    if fk.deferrable:
        fk_parts.append("deferrable=True")
        if fk.initially_deferred:
            fk_parts.append("initially_deferred=True")
    return f"pg.ForeignKey({', '.join(fk_parts)})"


def _unique_nulls_arg(nulls_not_distinct: bool) -> str:
    return f"nulls=pg.enums.UniqueNulls.{'NOT_DISTINCT' if nulls_not_distinct else 'DISTINCT'}"


def _render_unique_constraints(
    tbl: TableSnapshot,
    *,
    is_tt: bool,
    demoted_pk: tuple[str, ...] | None,
    inlined_unique_cols: frozenset[str],
    nullable_cols: frozenset[str],
) -> list[str]:
    out: list[str] = []
    seen_unique: set[tuple[str, ...]] = {("code",)} if is_tt else set()
    seen_unique.update((c,) for c in inlined_unique_cols)
    for uq in tbl.unique_constraints:
        if uq.columns not in seen_unique:
            seen_unique.add(uq.columns)
            ucols = ", ".join(f"cls.{c}" for c in uq.columns)
            n_arg = _unique_nulls_arg(uq.nulls_not_distinct)
            has_null = any(c in nullable_cols for c in uq.columns)
            out.append(f"pg.Unique({ucols}, {n_arg})" if has_null else f"pg.Unique({ucols})")
    if demoted_pk is not None and demoted_pk not in seen_unique:
        out.append(f"pg.Unique({', '.join(f'cls.{c}' for c in demoted_pk)})")
    return out


_ORDER_METHOD_SUFFIX: frozendict[str, str] = frozendict(
    {
        "DESC": ".desc()",
        "DESC NULLS LAST": ".desc(nulls_last=True)",
        "ASC NULLS FIRST": ".asc(nulls_first=True)",
    }
)


def _render_index_key(
    idx: IndexSnapshot,
    i: int,
    col: str,
    legacy_flag: list[bool],
) -> str:
    expr = idx.exprs[i] if i < len(idx.exprs) else None
    order = idx.column_orders[i] if i < len(idx.column_orders) else ""
    if expr is not None:
        legacy_flag.append(True)
        suffix = _ORDER_METHOD_SUFFIX.get(order, "")
        return f"pgm.legacy_index_expr({expr!r}){suffix}"
    return render_index_col(col, order)


def _render_index_constraint(
    idx: IndexSnapshot,
    col_types: Mapping[str, str],
    nullable_cols: frozenset[str],
    imports: set[str],
    legacy_flag: list[bool],
) -> str:
    col_args = ", ".join(
        _render_index_key(idx, i, c, legacy_flag) for i, c in enumerate(idx.columns)
    )
    i_parts = [col_args]
    if idx.using is not None and idx.using.lower() != "btree":
        i_parts.append(f"using=pg.enums.IndexMethod.{idx.using.upper()}")
    if idx.opclass is not None:
        i_parts.append(f"opclass={idx.opclass!r}")
    if idx.unique:
        i_parts.append("unique=True")
        if idx.where_sql is None and any(c in nullable_cols for c in idx.columns):
            i_parts.append(_unique_nulls_arg(idx.nulls_not_distinct))
    if idx.where_sql is not None:
        pred = translate_pg_predicate(idx.where_sql, col_types, imports)
        if pred is not None:
            i_parts.append(f"where={pred}")
        else:
            legacy_flag.append(True)
            i_parts.append(f"where=pgm.legacy_where({idx.where_sql!r})")
    return f"pg.Index({', '.join(i_parts)})"


def _render_table_indexes(
    ctx: _TableRenderCtx,
    col_types: Mapping[str, str],
    nullable_cols: frozenset[str],
) -> list[str]:
    out: list[str] = []
    seen_sigs: set[tuple[object, ...]] = set()
    col_map = ctx.tbl.column_map()
    for idx in ctx.tbl.indexes:
        if (
            not idx.columns
            or _is_plain_fk_index(idx, ctx.classified, col_map)
            or (_is_inlinable_plain_index(idx) and idx.columns[0] in ctx.hints.index_cols)
        ):
            continue
        sig = (
            idx.columns,
            idx.exprs,
            idx.column_orders,
            (idx.using or "btree").lower(),
            idx.opclass,
            idx.unique,
            idx.where_sql,
            idx.nulls_not_distinct,
        )
        if sig in seen_sigs:
            ctx.warnings.append(
                f"Table {ctx.cls_name} skipped duplicate identical index {idx.name!r} "
                f"on ({', '.join(idx.columns)})."
            )
            continue
        seen_sigs.add(sig)
        out.append(
            _render_index_constraint(idx, col_types, nullable_cols, ctx.imports, ctx.legacy_flag)
        )
    return out


def render_table_constraints(ctx: _TableRenderCtx, *, is_tt: bool = False) -> list[str]:
    tbl = ctx.tbl
    col_types = {c.name: normalize_pg_type(c.pg_type) for c in tbl.columns}
    nullable_cols = frozenset(c.name for c in tbl.columns if c.nullable)
    constraints: list[str] = []
    if ctx.multi_pk:
        constraints.append(f"pg.PrimaryKey({', '.join(f'cls.{c}' for c in ctx.pk_cols)})")
    constraints.extend(
        _render_unique_constraints(
            tbl,
            is_tt=is_tt,
            demoted_pk=ctx.demoted_pk,
            inlined_unique_cols=ctx.hints.unique_cols,
            nullable_cols=nullable_cols,
        )
    )
    constraints.extend(
        _render_table_fk_constraint(
            fk,
            target=ctx.target,
            schema=tbl.schema or "",
            cls_by_target=ctx.proj.cls_by_target,
        )
        for fk in ctx.classified.table_fks
    )
    for tc in tbl.temporal_constraints:
        t_cls = "pg.TemporalPrimaryKey" if tc.is_primary_key else "pg.TemporalUnique"
        constraints.append(
            f"{t_cls}({', '.join(f'cls.{c}' for c in (*tc.columns, tc.range_column))})"
        )
    for ck in tbl.checks:
        pred = translate_pg_predicate(ck.expr_sql, col_types, ctx.imports)
        if pred is not None:
            constraints.append(f"pg.Check({pred})")
        else:
            ctx.legacy_flag.append(True)
            constraints.append(f"pgm.legacy_check({ck.expr_sql!r})")
    constraints.extend(_render_table_indexes(ctx, col_types, nullable_cols))
    if tbl.partition_by is not None:
        pcols = ", ".join(f"cls.{c}" for c in tbl.partition_by.columns)
        constraints.append(f"pg.PartitionBy.{tbl.partition_by.strategy.lower()}({pcols})")
    return constraints


def _inline_fk_head(
    tbl: TableSnapshot,
    fk: FkSnapshot,
    cls_by_target: Mapping[str, str],
    *,
    target: str,
    projected: Mapping[str, TableSnapshot],
) -> tuple[str, list[str]]:
    ref_key = (
        _fk_target_key(fk, schema=tbl.schema or "", cls_by_target=cls_by_target) or fk.ref_table
    )
    if ref_key == target:
        args = [] if fk.ref_columns == tbl.pk_columns() else [repr(fk.ref_columns[0])]
        return "pg.self_fk", args
    ref_tbl = projected.get(ref_key)
    ref_cls = cls_by_target[ref_key]
    ref_expr = (
        ref_cls
        if ref_tbl is not None and ref_tbl.pk_columns() == fk.ref_columns
        else f"{ref_cls}.{fk.ref_columns[0]}"
    )
    return "pg.fk", [ref_expr]


def _unique_nulls_kwarg(col: ColumnSnapshot, *, nulls_not_distinct: bool) -> str | None:
    if not col.nullable:
        return None
    mode = "NOT_DISTINCT" if nulls_not_distinct else "DISTINCT"
    return f"nulls=pg.enums.UniqueNulls.{mode}"


def render_inline_fk_rhs(
    tbl: TableSnapshot,
    col: ColumnSnapshot,
    fk: FkSnapshot,
    cls_by_target: Mapping[str, str],
    *,
    target: str,
    projected: Mapping[str, TableSnapshot],
    unique: bool,
    nulls_not_distinct: bool = False,
) -> str:
    fn, fk_args = _inline_fk_head(tbl, fk, cls_by_target, target=target, projected=projected)
    on_del = ON_DELETE_MAP.get(fk.on_delete or "") or "no_action"
    fk_args.append(f"on_delete=pg.enums.OnDelete.{on_del.upper()}")
    if unique:
        fk_args.append("unique=True")
        if n_arg := _unique_nulls_kwarg(col, nulls_not_distinct=nulls_not_distinct):
            fk_args.append(n_arg)
    if fk.deferrable:
        fk_args.append("deferrable=True")
        if fk.initially_deferred:
            fk_args.append("initially_deferred=True")
    if col.nullable:
        fk_args.append("default=None")
    return f"{fn}({', '.join(fk_args)})"


_STAMP_COLUMNS = frozendict({"created_at": "pg.created_at()", "updated_at": "pg.updated_at()"})


def _stamp_specifier(col: ColumnSnapshot, *, unique: bool, index: bool) -> str | None:
    # Conventional `timestamptz NOT NULL DEFAULT now()` audit columns adopt pgdorm's stamps.
    if unique or index or col.nullable or col.name not in _STAMP_COLUMNS:
        return None
    if normalize_pg_type(col.pg_type) != "timestamp with time zone":
        return None
    return _STAMP_COLUMNS[col.name] if normalize_sql_expr(col.default_sql) == "now()" else None


def _render_plain_col_rhs(
    col: ColumnSnapshot,
    *,
    mapping: TableMapping,
    type_mods: Sequence[str],
    unique: bool,
    nulls_not_distinct: bool,
    index: bool,
    imports: set[str],
) -> str | None:
    if stamp := _stamp_specifier(col, unique=unique, index=index):
        return stamp
    col_args: list[str] = [*type_mods]
    if unique:
        col_args.append("unique=True")
        if n_arg := _unique_nulls_kwarg(col, nulls_not_distinct=nulls_not_distinct):
            col_args.append(n_arg)
    if index:
        col_args.append("index=True")
    def_arg = render_default_arg(
        col, migrate_serial_to_identity=mapping.migrate_serial_to_identity, imports=imports
    )
    if def_arg == SERVER_MANAGED_DEFAULT:
        col_args.append("server_managed=True")
    elif def_arg:
        col_args.append(f"default={def_arg}")
    elif col.nullable:
        col_args.append("default=None")
    return f"pg.col({', '.join(col_args)})" if col_args else None


def _render_column_rhs(
    col: ColumnSnapshot,
    ctx: _TableRenderCtx,
    *,
    is_single_pk: bool,
    inline_fk: FkSnapshot | None,
    type_mods: Sequence[str],
) -> str | None:
    if col.generated_expr is not None:
        gen_mode = "STORED" if col.generated_stored else "VIRTUAL"
        return f"pg.generated(mode=pg.enums.GeneratedMode.{gen_mode})"
    if is_single_pk:
        def_arg = render_default_arg(
            col,
            migrate_serial_to_identity=ctx.mapping.migrate_serial_to_identity,
            migrate_uuid_to_uuidv7=ctx.mapping.migrate_uuid_to_uuidv7,
            is_type_table=ctx.mapping.as_type_table,
            imports=ctx.imports,
        )
        if def_arg == SERVER_MANAGED_DEFAULT:
            return "pg.pk(server_managed=True)"
        return f"pg.pk(default={def_arg})" if def_arg else "pg.pk()"
    unique = col.name in ctx.hints.unique_cols
    nulls_not_distinct = col.name in ctx.hints.unique_nnd_cols
    if inline_fk is not None:
        return render_inline_fk_rhs(
            ctx.tbl,
            col,
            inline_fk,
            ctx.proj.cls_by_target,
            target=ctx.target,
            projected=ctx.proj.projected,
            unique=unique,
            nulls_not_distinct=nulls_not_distinct,
        )
    return _render_plain_col_rhs(
        col,
        mapping=ctx.mapping,
        type_mods=type_mods,
        unique=unique,
        nulls_not_distinct=nulls_not_distinct,
        index=col.name in ctx.hints.index_cols,
        imports=ctx.imports,
    )


def _render_enum_col_line(
    col: ColumnSnapshot, enum_info: AssimilatedEnumInfo, *, unique: bool
) -> str:
    ann_ty = f"{enum_info.enum_cls_name} | None" if col.nullable else enum_info.enum_cls_name
    if not unique and not col.nullable:
        return f"    {enum_info.pk_col_name}: pg.Col[{ann_ty}]"
    fk_args = [enum_info.cls_name, "on_delete=pg.enums.OnDelete.RESTRICT"]
    if unique:
        fk_args.append("unique=True")
    if col.nullable:
        fk_args.append("default=None")
    return f"    {enum_info.pk_col_name}: pg.Col[{ann_ty}] = pg.fk({', '.join(fk_args)})"


def _render_regular_col_line(col: ColumnSnapshot, ctx: _TableRenderCtx) -> str:
    inline_fk = ctx.classified.inline_by_col.get(col.name)
    is_single_pk = col.primary_key and not ctx.multi_pk and not ctx.has_temporal_pk
    type_mods: tuple[str, ...]
    tt_enum = ctx.tt_enum_by_target.get(inline_fk.ref_table) if inline_fk is not None else None
    if tt_enum is not None:
        py_ty, type_mods = tt_enum, ()
    else:
        py_ty, type_mods = map_col_type_and_mods(
            col.pg_type,
            ctx.imports,
            ctx.warnings,
            f"{ctx.cls_name}.{col.name}",
            allow_inline_mods=(
                col.generated_expr is None and not is_single_pk and inline_fk is None
            ),
        )
    ann_ty = f"{py_ty} | None" if col.nullable else py_ty
    rhs = _render_column_rhs(
        col,
        ctx,
        is_single_pk=is_single_pk,
        inline_fk=inline_fk,
        type_mods=type_mods,
    )
    if (
        tt_enum is not None
        and inline_fk is not None
        and rhs
        == f"pg.fk({ctx.proj.cls_by_target[inline_fk.ref_table]}, "
        "on_delete=pg.enums.OnDelete.RESTRICT)"
    ):
        rhs = None
    return (
        f"    {col.name}: pg.Col[{ann_ty}]"
        if rhs is None
        else f"    {col.name}: pg.Col[{ann_ty}] = {rhs}"
    )


def render_table_columns(ctx: _TableRenderCtx) -> list[str]:
    lines: list[str] = []
    for col in ctx.tbl.columns:
        if (enum_info := ctx.enum_info_by_type.get(normalize_pg_type(col.pg_type))) is not None:
            lines.append(
                _render_enum_col_line(col, enum_info, unique=col.name in ctx.hints.unique_cols)
            )
            continue
        lines.append(_render_regular_col_line(col, ctx))
    return lines

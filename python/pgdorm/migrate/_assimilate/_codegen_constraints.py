from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.migrate._assimilate._adoption import TableMapping
from pgdorm.migrate._assimilate._codegen_enums import AssimilatedEnumInfo
from pgdorm.migrate._assimilate._codegen_expr import render_index_col, translate_pg_predicate
from pgdorm.migrate._assimilate._codegen_project import ScaffoldProjection
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    FkSnapshot,
    IndexSnapshot,
    TableSnapshot,
    normalize_pg_type,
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
    if (fk.ref_schema or schema) != schema:
        return (
            f"Table {cls_name} FK {fk.name!r} targets external schema "
            f"{fk.ref_schema!r}.{fk.ref_table!r}; preserved untouched in DB.",
            f"# Preserved external FK {fk.name!r}: {fk.columns} -> "
            f"{fk.ref_schema}.{fk.ref_table}({cols_s})",
        )
    if fk.ref_table not in emitted_so_far and fk.ref_table != target:
        ref_lbl = cls_by_target.get(fk.ref_table, fk.ref_table)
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
    if idx.columns not in classified.fk_auto_index_cols or idx.unique or any(idx.column_orders):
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
    fk: FkSnapshot, *, target: str, cls_by_target: Mapping[str, str]
) -> str:
    lrefs_t = format_tuple_literal([f"cls.{c}" for c in fk.columns])
    ref_pfx = "cls" if fk.ref_table == target else cls_by_target[fk.ref_table]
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


def _render_index_constraint(
    idx: IndexSnapshot,
    col_types: Mapping[str, str],
    nullable_cols: frozenset[str],
    imports: set[str],
    legacy_flag: list[bool],
) -> str:
    col_args = ", ".join(
        render_index_col(c, idx.column_orders[i] if i < len(idx.column_orders) else "")
        for i, c in enumerate(idx.columns)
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
        _render_table_fk_constraint(fk, target=ctx.target, cls_by_target=ctx.proj.cls_by_target)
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
    for idx in tbl.indexes:
        skip = (
            not idx.columns
            or any(idx.exprs)
            or _is_plain_fk_index(idx, ctx.classified, tbl.column_map())
            or (_is_inlinable_plain_index(idx) and idx.columns[0] in ctx.hints.index_cols)
        )
        if not skip:
            constraints.append(
                _render_index_constraint(
                    idx, col_types, nullable_cols, ctx.imports, ctx.legacy_flag
                )
            )
    if tbl.partition_by is not None:
        pcols = ", ".join(f"cls.{c}" for c in tbl.partition_by.columns)
        constraints.append(f"pg.PartitionBy.{tbl.partition_by.strategy.lower()}({pcols})")
    return constraints

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.migrate._assimilate._audit import _is_fk_covered_in_snapshot
from pgdorm.migrate._catalog import ColumnSnapshot, FkSnapshot, IndexSnapshot, TableSnapshot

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


def format_tuple_literal(items: Sequence[str]) -> str:
    joined = ", ".join(items)
    return f"({joined},)" if len(items) == 1 else f"({joined})"


def _can_inline_fk(
    tbl: TableSnapshot,
    fk: FkSnapshot,
    target: str,
    inline_by_col: Mapping[str, FkSnapshot],
) -> bool:
    if len(fk.columns) != 1 or fk.ref_table == target or fk.columns[0] in inline_by_col:
        return False
    col_obj = tbl.column_map().get(fk.columns[0])
    return (
        col_obj is not None
        and col_obj.default_sql is None
        and not col_obj.primary_key
        and not col_obj.identity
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
    if (fk.ref_schema or schema) != schema:
        warning = (
            f"Table {cls_name} FK {fk.name!r} targets external schema "
            f"{fk.ref_schema!r}.{fk.ref_table!r}; preserved untouched in DB."
        )
        comment = (
            f"# Preserved external FK {fk.name!r}: {fk.columns} -> "
            f"{fk.ref_schema}.{fk.ref_table}({', '.join(fk.ref_columns)})"
        )
        return warning, comment
    if fk.ref_table not in emitted_so_far and fk.ref_table != target:
        warning = (
            f"Table {cls_name} FK {fk.name!r} closes an FK cycle to "
            f"{cls_by_target.get(fk.ref_table, fk.ref_table)}; preserved untouched in DB."
        )
        comment = (
            f"# Preserved cycle FK {fk.name!r}: {fk.columns} -> "
            f"{fk.ref_table}({', '.join(fk.ref_columns)})"
        )
        return warning, comment
    return None


def classify_table_fks(
    tbl: TableSnapshot,
    *,
    target: str,
    cls_name: str,
    schema: str,
    bind_mode: bool,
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
        if _can_inline_fk(tbl, fk, target, inline_by_col):
            inline_by_col[fk.columns[0]] = fk
        else:
            table_fks.append(fk)
        if not bind_mode or _is_fk_covered_in_snapshot(tbl, fk.columns):
            auto_idx.add(fk.columns)

    return ClassifiedFks(
        inline_by_col=inline_by_col,
        table_fks=tuple(table_fks),
        deferred_comments=tuple(deferred_comments),
        preserved_constraints=tuple(preserved),
        fk_auto_index_cols=frozenset(auto_idx),
    )


def _render_table_fk_constraint(
    tbl: TableSnapshot,
    fk: FkSnapshot,
    *,
    target: str,
    cls_by_target: Mapping[str, str],
    bind_mode: bool,
) -> str:
    lrefs_t = format_tuple_literal([repr(c) for c in fk.columns])
    if fk.ref_table == target:
        rrefs_items = [repr(c) for c in fk.ref_columns]
    else:
        ref_cls = cls_by_target[fk.ref_table]
        rrefs_items = [f"{ref_cls}.{c}" for c in fk.ref_columns]
    rrefs_t = format_tuple_literal(rrefs_items)
    fk_parts = [f"local_refs={lrefs_t}", f"ref_cols={rrefs_t}"]
    on_del = ON_DELETE_MAP.get(fk.on_delete or "")
    if on_del and on_del != "no_action":
        fk_parts.append(f"on_delete={on_del!r}")
    if bind_mode and not _is_fk_covered_in_snapshot(tbl, fk.columns):
        fk_parts.append("auto_index=False")
    if fk.deferrable:
        fk_parts.append("deferrable=True")
        if fk.initially_deferred:
            fk_parts.append("initially_deferred=True")
    return f"pg.ForeignKey({', '.join(fk_parts)})"


def _render_unique_constraints(
    tbl: TableSnapshot,
    *,
    is_tt: bool,
    demoted_pk: tuple[str, ...] | None,
) -> list[str]:
    out: list[str] = []
    seen_unique: set[tuple[str, ...]] = {("code",)} if is_tt else set()
    for uq in tbl.unique_constraints:
        if uq.columns not in seen_unique:
            seen_unique.add(uq.columns)
            ucols = ", ".join(repr(c) for c in uq.columns)
            out.append(f"pg.Unique({ucols})")
    if demoted_pk is not None and demoted_pk not in seen_unique:
        out.append(f"pg.Unique({', '.join(repr(c) for c in demoted_pk)})")
    return out


def _render_index_col(col: str, order: str) -> str:
    if order == "DESC":
        return f"pg.Index.desc({col!r})"
    if order == "DESC NULLS LAST":
        return f"pg.Index.desc({col!r}, nulls_last=True)"
    if order == "ASC NULLS FIRST":
        return f"pg.Index.asc({col!r}, nulls_first=True)"
    return repr(col)


def _render_index_constraint(idx: IndexSnapshot) -> str:
    orders = idx.column_orders
    col_args = ", ".join(
        _render_index_col(c, orders[i] if i < len(orders) else "")
        for i, c in enumerate(idx.columns)
    )
    i_parts = [col_args]
    if idx.unique:
        i_parts.append("unique=True")
    if idx.where_sql is not None:
        i_parts.append(f"where={idx.where_sql!r}")
    return f"pg.Index({', '.join(i_parts)})"


def render_table_constraints(
    tbl: TableSnapshot,
    *,
    target: str,
    is_tt: bool,
    multi_pk: bool,
    pk_cols_list: Sequence[str],
    demoted_pk: tuple[str, ...] | None,
    classified: ClassifiedFks,
    cls_by_target: Mapping[str, str],
    bind_mode: bool,
) -> list[str]:
    constraints: list[str] = []
    if multi_pk:
        constraints.append(f"pg.PrimaryKey({', '.join(repr(c) for c in pk_cols_list)})")
    constraints.extend(_render_unique_constraints(tbl, is_tt=is_tt, demoted_pk=demoted_pk))
    constraints.extend(
        _render_table_fk_constraint(
            tbl, fk, target=target, cls_by_target=cls_by_target, bind_mode=bind_mode
        )
        for fk in classified.table_fks
    )
    for tc in tbl.temporal_constraints:
        t_cls = "pg.TemporalPrimaryKey" if tc.is_primary_key else "pg.TemporalUnique"
        tcols = ", ".join(repr(c) for c in (*tc.columns, tc.range_column))
        constraints.append(f"{t_cls}({tcols})")
    constraints.extend(f"pg.Check(expr_sql={ck.expr_sql!r})" for ck in tbl.checks)
    col_map = tbl.column_map()
    for idx in tbl.indexes:
        is_plain_fk_idx = (
            idx.columns in classified.fk_auto_index_cols
            and not idx.unique
            and not any(idx.column_orders)
            and (
                idx.where_sql is None
                or (
                    len(idx.columns) == 1
                    and col_map.get(idx.columns[0]) is not None
                    and col_map[idx.columns[0]].nullable
                    and idx.where_sql.lower() == f"{idx.columns[0].lower()} is not null"
                )
            )
        )
        if is_plain_fk_idx:
            continue
        constraints.append(_render_index_constraint(idx))
    return constraints


def render_inline_fk_rhs(
    tbl: TableSnapshot,
    col: ColumnSnapshot,
    fk: FkSnapshot,
    cls_by_target: Mapping[str, str],
    *,
    bind_mode: bool,
) -> str:
    fk_args = [f"{cls_by_target[fk.ref_table]}.{fk.ref_columns[0]}"]
    on_del = ON_DELETE_MAP.get(fk.on_delete or "")
    if on_del and on_del != "no_action":
        fk_args.append(f"on_delete={on_del!r}")
    if bind_mode and not _is_fk_covered_in_snapshot(tbl, fk.columns):
        fk_args.append("auto_index=False")
    if fk.deferrable:
        fk_args.append("deferrable=True")
        if fk.initially_deferred:
            fk_args.append("initially_deferred=True")
    if col.nullable:
        fk_args.append("default=None")
    return f"pg.fk({', '.join(fk_args)})"

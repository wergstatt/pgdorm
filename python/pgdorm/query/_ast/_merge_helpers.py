"""Helper dataclasses and validators for `Merge[T, S]` AST construction."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ExprBase,
    NamedExpr,
    PgType,
    QueryBuildError,
    Table,
    UnsetType,
)
from pgdorm.query._ast._dml import _check_assign_column
from pgdorm.query._ast._setop_cte import infer_projected_cols
from pgdorm.query._ast._sources import (
    AnyCte,
    Cte,
    CteRef,
    ReadQuery,
    RecursiveCte,
    WriteCte,
    _pg_types_compatible,
    is_concrete_table,
    unwrap_table_cls,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeWhenClause:
    """Single `WHEN [NOT] MATCHED [BY SOURCE] [AND cond] THEN ...` arm of a `MERGE`."""

    match_kind: str  # "matched" | "not_matched" | "not_matched_by_source"
    action: str  # "update" | "insert" | "delete" | "do_nothing"
    condition: ExprBase | None = None
    assignments: tuple[tuple[str, object], ...] = ()
    by_name: bool = False
    exclude: tuple[str, ...] = ()
    target_ref_keys: frozenset[str] = frozenset()


def check_merge_target_col(
    table: type[Table],
    t_cols: Mapping[str, ColBase],
    col_name: str,
    *,
    context: str,
    is_insert: bool,
) -> None:
    if col_name not in t_cols:
        raise QueryBuildError(f"Unknown target column '{col_name}' on {table.__name__}")
    col = t_cols[col_name]
    if getattr(col, "generated", None) is not None:
        raise QueryBuildError(f"Cannot write generated column '{col_name}' on {table.__name__}")
    if not is_insert:
        _check_assign_column(table, col_name, context=context, allow_stamps=True)


def check_merge_value_source(
    value: object,
    *,
    table: type[Table],
    source: object,
    src_cte_name: str | None,
    forbid_source: bool,
    context: str,
) -> None:
    if not forbid_source:
        return
    ctx = context.removeprefix("Merge.")
    if (
        isinstance(value, NamedExpr)
        and src_cte_name is not None
        and getattr(value.node, "table", None) == src_cte_name
    ):
        raise QueryBuildError(f"{ctx} cannot reference source column '{src_cte_name}.{value.name}'")
    if (
        isinstance(value, ColBase)
        and is_concrete_table(source)
        and getattr(value, "owner", None) is unwrap_table_cls(source)
        and unwrap_table_cls(source) is not table
    ):
        raise QueryBuildError(f"{ctx} cannot reference source column '{value.name}'")


def _extract_select_proj_entry(item: object) -> tuple[str, str]:
    if isinstance(item, ColBase):
        return item.name, item.pg_type
    if isinstance(item, (AliasedExpr, NamedExpr)):
        return item.name, getattr(item, "_pg_type", None) or "text"
    raise QueryBuildError("Merge Select source expression in .columns(...) requires .alias(...)")


def _validate_select_source_cols(source: ReadQuery[object]) -> dict[str, str]:
    exp_cols: Sequence[object] = getattr(source, "explicit_columns", ())
    src_inner = getattr(source, "source", None)
    needs_cols = (
        getattr(source, "joins", ())
        or src_inner is None
        or isinstance(src_inner, (Cte, WriteCte, RecursiveCte, CteRef))
    )
    if not exp_cols and needs_cols:
        raise QueryBuildError("Merge Select source for by_name=True needs .columns(...)")
    if exp_cols:
        out: dict[str, str] = {}
        for item in exp_cols:
            cname, pg_t = _extract_select_proj_entry(item)
            if cname in out:
                raise QueryBuildError(f"Duplicate source column '{cname}' in Merge Select source")
            out[cname] = pg_t
        return out
    proj = infer_projected_cols(source)
    if not proj:
        raise QueryBuildError("Merge Select source for by_name=True needs .columns(...)")
    return dict(proj)


def resolve_merge_source_col_types(
    source: object, source_rows: tuple[object, ...], source_row_type: type[object] | None
) -> dict[str, str]:
    if source is None and not source_rows:
        raise QueryBuildError("Merge by_name=True requires .using(...) or .using_rows(...) first")
    if isinstance(source, (Cte, WriteCte, RecursiveCte, CteRef)):
        if not source._projected_cols:
            raise QueryBuildError(
                f"CTE '{source.name}' must project named columns for by_name=True in Merge"
            )
        return dict(source._projected_cols)
    if is_concrete_table(source):
        return {
            c: col.pg_type
            for c, col in getattr(unwrap_table_cls(source), "__pg_columns__", {}).items()
        }
    if isinstance(source, ReadQuery):
        return _validate_select_source_cols(source)
    if source_row_type is not None and is_concrete_table(source_row_type):
        return {c: col.pg_type for c, col in getattr(source_row_type, "__pg_columns__", {}).items()}
    return {}


def _check_one_merge_col_type(
    table: type[Table],
    t_cols: Mapping[str, ColBase],
    cname: str,
    s_pg: str,
    *,
    is_table_source: bool,
) -> None:
    t_col = t_cols.get(cname)
    if t_col is None or getattr(t_col, "generated", None) is not None:
        if is_table_source:
            return
        raise QueryBuildError(
            f"Source column '{cname}' does not match a writable column on {table.__name__}"
        )
    if getattr(t_col, "identity", False):
        return
    a = PgType.parse(t_col.pg_type).canonical
    b = PgType.parse(s_pg).canonical
    if not _pg_types_compatible(a, b):
        raise QueryBuildError(
            f"Incompatible column type for Merge by_name on '{cname}': "
            f"target {t_col.pg_type!r} vs source {s_pg!r}"
        )


def validate_merge_by_name_types(
    table: type[Table],
    src_types: Mapping[str, str],
    *,
    exclude: set[str] | frozenset[str] = frozenset(),
    is_table_source: bool = False,
) -> None:
    t_cols: Mapping[str, ColBase] = getattr(table, "__pg_columns__", {})
    for cname, s_pg in src_types.items():
        if cname not in exclude:
            _check_one_merge_col_type(table, t_cols, cname, s_pg, is_table_source=is_table_source)


def _extract_merge_source_col_name(s_col: object, src_cte: AnyCte | None) -> str:
    if isinstance(s_col, NamedExpr):
        tbl_ref = getattr(s_col.node, "table", None)
        if src_cte is None or tbl_ref != src_cte.name:
            raise QueryBuildError(f"Column '{tbl_ref}.{s_col.name}' does not belong to source CTE")
        return s_col.name
    if isinstance(s_col, ColBase):
        return s_col.name
    raise QueryBuildError(f"Unsupported Merge.on() source column: {s_col!r}")


def _resolve_single_merge_key(
    table: type[Table],
    src_tbl: type[Table] | None,
    src_cte: AnyCte | None,
    key: ColBase,
) -> tuple[str, str]:
    owner = getattr(key, "owner", None)
    if owner is not None and not issubclass(table, owner):
        raise QueryBuildError(f"Column '{key.name}' does not belong to {table.__name__}")
    if src_cte is not None and src_cte._projected_cols and key.name not in src_cte._projected_cols:
        raise QueryBuildError(f"Column '{key.name}' is not projected by CTE '{src_cte.name}'")
    if src_tbl is not None and key.name not in getattr(src_tbl, "__pg_columns__", {}):
        raise QueryBuildError(
            f"Column '{key.name}' does not exist on source table {src_tbl.__name__}"
        )
    return (key.name, key.name)


def _resolve_pair_merge_key(
    table: type[Table],
    src_tbl: type[Table] | None,
    src_cte: AnyCte | None,
    t_col: object,
    s_col: object,
) -> tuple[str, str]:
    if not isinstance(t_col, ColBase):
        raise QueryBuildError("Merge.on((target, source)) expects target Col")
    t_owner = getattr(t_col, "owner", None)
    if t_owner is not None and not issubclass(table, t_owner):
        raise QueryBuildError(
            f"Merge.on() left column '{t_col.name}' does not belong to {table.__name__}"
        )
    if isinstance(s_col, ColBase) and src_tbl is not None:
        s_owner = getattr(s_col, "owner", None)
        if s_owner is not None and not issubclass(src_tbl, s_owner):
            raise QueryBuildError(
                f"Merge.on() right column '{s_col.name}' does not belong to source table "
                f"{src_tbl.__name__}"
            )
    return (t_col.name, _extract_merge_source_col_name(s_col, src_cte))


def _resolve_one_merge_key(
    table: type[Table], source: object, src_cte: AnyCte | None, key: object
) -> tuple[str, str]:
    src_tbl = unwrap_table_cls(source) if is_concrete_table(source) else None
    if isinstance(key, ColBase):
        return _resolve_single_merge_key(table, src_tbl, src_cte, key)  # ty: ignore[invalid-argument-type]
    if isinstance(key, tuple) and len(key) == 2:
        return _resolve_pair_merge_key(table, src_tbl, src_cte, key[0], key[1])  # ty: ignore[invalid-argument-type]
    raise QueryBuildError(
        f"Unsupported Merge.on() key {key!r}; use .on(Target.col) or .on((Target.col, Source.col))"
    )


def check_merge_update_not_empty(
    table: type[Table],
    on_pairs: tuple[tuple[str, str], ...],
    src_names: tuple[str, ...],
    excl: tuple[str, ...],
    pairs: tuple[tuple[str, object], ...],
) -> None:
    if pairs:
        return
    t_cols: Mapping[str, ColBase] = getattr(table, "__pg_columns__", {})
    on_set, excl_set = {tc for tc, _ in on_pairs}, set(excl)
    matched = [
        c
        for c in src_names
        if c in t_cols
        and c not in on_set
        and c not in excl_set
        and not getattr(t_cols[c], "immutable", False)
        and not getattr(t_cols[c], "identity", False)
        and getattr(t_cols[c], "generated", None) is None
        and not getattr(t_cols[c], "is_created_at", False)
        and not getattr(t_cols[c], "is_updated_at", False)
    ]
    if not matched:
        raise QueryBuildError("Merge.when_matched_update(by_name=True) matched 0 columns")


def check_merge_insert_required(
    table: type[Table],
    src_names: tuple[str, ...],
    excl: tuple[str, ...],
    pairs: tuple[tuple[str, object], ...],
) -> None:
    t_cols: Mapping[str, ColBase] = getattr(table, "__pg_columns__", {})
    provided = (set(src_names) - set(excl)) | {k for k, _ in pairs}
    missing = [
        c
        for c, col in t_cols.items()
        if not getattr(col, "nullable", False)
        and not getattr(col, "identity", False)
        and getattr(col, "generated", None) is None
        and not getattr(col, "server_managed", False)
        and not getattr(col, "is_created_at", False)
        and not getattr(col, "is_updated_at", False)
        and not getattr(col, "is_public_id", False)
        and getattr(col, "default_sql", None) is None
        and getattr(col, "default_factory", None) is None
        and isinstance(getattr(col, "default", UnsetType()), UnsetType)
        and c not in provided
    ]
    if missing:
        raise QueryBuildError(
            f"Merge.when_not_matched_insert(by_name=True) missing required cols {missing}"
        )


def resolve_merge_on_pairs(
    table: type[Table],
    source: object,
    keys: Sequence[object],
) -> tuple[tuple[str, str], ...]:
    src_cte = source if isinstance(source, (Cte, WriteCte, RecursiveCte, CteRef)) else None
    return tuple(_resolve_one_merge_key(table, source, src_cte, k) for k in keys)

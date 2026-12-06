from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery
from pgdorm.model import AnyTable, Expr, StiVariantInfo, Table


def resolve_schema(tbl: AnyTable, search_path: str | None) -> str | None:
    if tbl.__pg_temp_mode__ is not None:
        return "pg_temp"
    return tbl.__pg_schema__ or search_path


def compile_type_table_seed(
    tbl: AnyTable, *, search_path: str | None = None
) -> tuple[str, RustCompiledQuery]:
    pk_name = f"{tbl.__pg_table__}_id"
    compiled = RustCompiledQuery.compile_type_table_seed(
        tbl.__pg_schema__ or search_path,
        tbl.__pg_table__,
        pk_name,
        tbl.__pg_columns__[pk_name].rust_pg_type,
        list(tbl.__pg_type_seeds__),
    )
    return compiled.sql, compiled


def compile_create_partition(
    parent: type[Table],
    *,
    name: str,
    for_values: str | None = None,
    default: bool = False,
    search_path: str | None = None,
) -> RustCompiledDdl:
    return RustCompiledDdl.create_partition(
        parent.__pg_schema__ or search_path,
        parent.__pg_table__,
        name,
        for_values=for_values,
        is_default=default,
    )


def and_filter(base: Expr[bool] | None, extra: Expr[bool] | None) -> Expr[bool] | None:
    if base is None:
        return extra
    if extra is None:
        return base
    return base & extra


def relation_filter(
    tbl: AnyTable,
    *,
    qualifier: str | None = None,
    include_user_filters: bool = True,
) -> Expr[bool] | None:
    """Return implicit default predicates for `tbl` (STI discriminator + `default_filter`s)."""
    combined: Expr[bool] | None = None
    if isinstance(tbl.__pg_inheritance__, StiVariantInfo):
        sti_info = tbl.__pg_inheritance__
        col = tbl.__pg_columns__[sti_info.discriminator_col]
        if qualifier is not None:
            col = col._with_alias(qualifier)
        combined = col._eq_raw(sti_info.variant)
    if include_user_filters and tbl.__pg_filters__:
        target: AnyTable = tbl.alias(qualifier) if qualifier is not None else tbl
        for fn in tbl.__pg_filters__:
            pred = fn(target)
            if pred is not None:
                combined = and_filter(combined, pred)
    return combined

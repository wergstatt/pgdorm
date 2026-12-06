from dataclasses import dataclass

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import IndexMethod, IndexOrder
from pgdorm.model import SchemaLintError
from pgdorm.query import compile as compile_query
from pgdorm.view._view import MaterializedView, View


def validate_refresh_concurrently(view_cls: type[MaterializedView]) -> None:
    """Lint that `REFRESH MATERIALIZED VIEW CONCURRENTLY` has a non-partial UNIQUE index."""
    has_full_unique = any(
        idx.unique and idx.where_sql is None for idx in view_cls.__pg_resolved_indexes__
    )
    if not has_full_unique:
        raise SchemaLintError(
            f"MaterializedView {view_cls.__name__!r}: refresh(concurrently=True) requires "
            "at least one pg.Index(..., unique=True) without a WHERE clause."
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _CreateIndexSpec:
    schema: str
    table: str
    name: str
    columns: list[str]
    column_orders: list[IndexOrder]
    unique: bool
    nulls_not_distinct: bool
    concurrently: bool
    where_sql: str | None
    using: IndexMethod
    opclass: str | None
    exprs: list[str | None]


def compile_create_view(
    view_cls: type[View],
    *,
    or_replace: bool = True,
    if_not_exists: bool = False,
) -> list[RustCompiledDdl]:
    """Compile CREATE [MATERIALIZED] VIEW, indexes (for matviews), and optional COMMENT DDL."""
    schema = view_cls.__pg_schema__ or "public"
    name = view_cls.__pg_table__
    query_sql = compile_query(view_cls.__query__(), search_path=schema).sql
    ddls: list[RustCompiledDdl] = []
    if view_cls.__pg_is_materialized_view__:
        ddls.append(
            RustCompiledDdl.create_materialized_view(
                schema,
                name,
                query_sql,
                with_data=view_cls.__pg_with_data__,
                if_not_exists=if_not_exists,
            )
        )
        for idx in view_cls.__pg_resolved_indexes__:
            spec = _CreateIndexSpec(
                schema=schema,
                table=name,
                name=idx.name,
                columns=list(idx.columns),
                column_orders=list(idx.column_orders),
                unique=idx.unique,
                nulls_not_distinct=idx.nulls_not_distinct,
                concurrently=False,
                where_sql=idx.where_sql,
                using=idx.using,
                opclass=idx.opclass,
                exprs=list(idx.exprs),
            )
            ddls.append(RustCompiledDdl.create_index(spec))
        if view_cls.__pg_comment__ is not None:
            ddls.append(
                RustCompiledDdl.set_comment(
                    "materialized_view", schema, name, None, view_cls.__pg_comment__
                )
            )
        return ddls
    ddls.append(RustCompiledDdl.create_view(schema, name, query_sql, or_replace=or_replace))
    if view_cls.__pg_comment__ is not None:
        ddls.append(
            RustCompiledDdl.set_comment("view", schema, name, None, view_cls.__pg_comment__)
        )
    return ddls


def compile_drop_view(
    view_cls: type[View],
    *,
    if_exists: bool = True,
    cascade: bool = False,
) -> RustCompiledDdl:
    schema = view_cls.__pg_schema__ or "public"
    name = view_cls.__pg_table__
    if view_cls.__pg_is_materialized_view__:
        return RustCompiledDdl.drop_materialized_view(
            schema, name, if_exists=if_exists, cascade=cascade
        )
    return RustCompiledDdl.drop_view(schema, name, if_exists=if_exists, cascade=cascade)


def compile_refresh_materialized_view(
    view_cls: type[MaterializedView],
    *,
    concurrently: bool = False,
    with_data: bool = True,
) -> RustCompiledDdl:
    if not (isinstance(view_cls, type) and issubclass(view_cls, MaterializedView)):
        raise SchemaLintError(f"refresh() requires a MaterializedView subclass, got {view_cls!r}.")
    if concurrently:
        validate_refresh_concurrently(view_cls)
    schema = view_cls.__pg_schema__ or "public"
    return RustCompiledDdl.refresh_materialized_view(
        schema, view_cls.__pg_table__, concurrently=concurrently, with_data=with_data
    )

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, assert_never, get_type_hints

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import IndexMethod, IndexOrder, JoinKind
from pgdorm.model import (
    Col,
    ColBase,
    Index,
    SchemaLintError,
    Table,
    camel_to_snake,
    col,
    compile_static_select_sql,
    extract_class_annotations,
    resolve_constraints,
    resolve_pg_type,
    validate_reserved_schema,
)
from pgdorm.query import AllTableCols, Select, SelectedCols, SelectedExprs
from pgdorm.query import compile as compile_query

_PG_TYPE_ALIASES: frozendict[str, str] = frozendict(
    {
        "int2": "smallint",
        "int4": "integer",
        "int8": "bigint",
        "float4": "real",
        "float8": "double precision",
        "bool": "boolean",
        "varchar": "character varying",
        "timestamptz": "timestamp with time zone",
        "decimal": "numeric",
    }
)


def _normalize_pg_type(raw: str) -> str:
    lowered = " ".join(raw.strip().lower().split())
    base = lowered.split("(", 1)[0].strip()
    return _PG_TYPE_ALIASES.get(base, base)


def _table_map_for_select(query: Select[object]) -> tuple[dict[str, type[Table]], set[str]]:
    tables: dict[str, type[Table]] = {}
    nullable_aliases: set[str] = set()
    src = query._source
    if hasattr(src, "table"):
        tbl: type[Table] = getattr(src, "table", Table)
        alias = str(getattr(src, "alias", None) or tbl.__pg_table__)
        tables[alias] = tables[tbl.__pg_table__] = tbl
    for join in query._joins:
        if join.kind in (JoinKind.RIGHT, JoinKind.FULL):
            nullable_aliases.update(tables)
        target = join.target
        if hasattr(target, "table"):
            jtbl: type[Table] = getattr(target, "table", Table)
            jalias = str(getattr(target, "alias", None) or jtbl.__pg_table__)
            tables[jalias] = tables[jtbl.__pg_table__] = jtbl
            if join.kind in (JoinKind.LEFT, JoinKind.FULL):
                nullable_aliases.add(jalias)
                nullable_aliases.add(jtbl.__pg_table__)
    return tables, nullable_aliases


def _lookup_col_info(
    tables: dict[str, type[Table]],
    nullable_aliases: set[str],
    qual: str | None,
    col_name: str,
) -> tuple[str | None, bool | None]:
    if qual is not None and qual in tables and (col := tables[qual].__pg_columns__.get(col_name)):
        return col.pg_type, col.nullable or (qual in nullable_aliases)
    for alias, tbl in tables.items():
        col = tbl.__pg_columns__.get(col_name)
        if col is not None:
            return col.pg_type, col.nullable or (alias in nullable_aliases)
    return None, None


def extract_projection(
    cls_name: str,
    query: Select[object],
) -> tuple[tuple[str, str | None, bool | None], ...]:
    """Return `(name, pg_type, nullable)` for every projected column of `query`."""
    tables, nullable_aliases = _table_map_for_select(query)
    match query._projection:
        case AllTableCols():
            src = query._source
            if not hasattr(src, "table"):
                raise SchemaLintError(
                    f"View {cls_name!r}: __query__() must project explicit columns or a Table."
                )
            tbl: type[Table] = getattr(src, "table", Table)
            return tuple(
                (
                    (c := tbl.__pg_columns__[n]).name,
                    c.pg_type,
                    c.nullable or (tbl.__pg_table__ in nullable_aliases),
                )
                for n in tbl.__pg_column_order__
            )
        case SelectedCols(cols=cols, pg_types=pg_types):
            return tuple(
                (name, (pg_types[idx] if idx < len(pg_types) else None) or pg_t, nullable)
                for idx, (qual, name) in enumerate(cols)
                for pg_t, nullable in (_lookup_col_info(tables, nullable_aliases, qual, name),)
            )
        case SelectedExprs(meta=meta):
            out: list[tuple[str, str | None, bool | None]] = []
            for idx, (col_name, pg_t) in enumerate(meta):
                if not col_name:
                    raise SchemaLintError(
                        f"View {cls_name!r}: projected expression at position {idx} has no "
                        "column name; use .alias('<name>')."
                    )
                src_t, nullable = _lookup_col_info(tables, nullable_aliases, None, col_name)
                out.append((col_name, pg_t or src_t, nullable))
            return tuple(out)
        case _ as unreachable:
            assert_never(unreachable)


def lint_view_projection(
    cls_name: str,
    declared: Sequence[ColBase],
    query: Select[object],
) -> None:
    """Verify declared `Col[...]` fields match `query`'s projection."""
    projected = extract_projection(cls_name, query)
    decl_names = [c.name for c in declared]
    proj_names = [p[0] for p in projected]
    if decl_names != proj_names:
        raise SchemaLintError(
            f"View {cls_name!r}: declared columns {decl_names} do not match "
            f"__query__() projection {proj_names}."
        )
    for decl_col, (proj_name, proj_type, proj_nullable) in zip(declared, projected, strict=True):
        if proj_type is not None and _normalize_pg_type(decl_col.pg_type) != _normalize_pg_type(
            proj_type
        ):
            raise SchemaLintError(
                f"View {cls_name!r}.{proj_name}: declared type {decl_col.pg_type!r} does not match "
                f"projected type {proj_type!r}."
            )
        if proj_nullable is not None and decl_col.nullable != proj_nullable:
            raise SchemaLintError(
                f"View {cls_name!r}.{proj_name}: declared nullable={decl_col.nullable} does not "
                f"match projected nullable={proj_nullable}."
            )


def _find_view_schema(mro: tuple[type, ...]) -> str | None:
    return next(
        (
            sch
            for base in mro[1:]
            if base not in (View, Table)
            and issubclass(base, View)
            and getattr(base, "__pg_abstract__", False)
            and (sch := getattr(base, "__pg_schema__", None)) is not None
        ),
        None,
    )


def _build_view_columns(cls: type[View]) -> tuple[dict[str, ColBase], tuple[str, ...]]:
    all_hints = get_type_hints(cls, include_extras=True)
    own_anns = extract_class_annotations(dict(cls.__dict__))
    columns: dict[str, ColBase] = {}
    order: list[str] = []
    for attr_name in own_anns:
        if attr_name.startswith("_"):
            continue
        hint = all_hints.get(attr_name)
        resolved = resolve_pg_type(hint, col_origin=Col)  # ty: ignore[invalid-type-form]
        spec = col()
        descriptor: ColBase = Col(
            name=attr_name,
            resolved=resolved,
            owner=cls,
            spec=spec,
        )
        setattr(cls, attr_name, descriptor)
        columns[attr_name] = descriptor
        order.append(attr_name)
    if not order:
        raise SchemaLintError(f"View {cls.__name__!r} must declare at least one Col[...] column.")
    return columns, tuple(order)


def _validate_view_schema(cls_name: str, schema: str | None, mro: tuple[type, ...]) -> str:
    resolved = schema if schema is not None else _find_view_schema(mro)
    if not resolved or not resolved.strip():
        raise SchemaLintError(
            f'View {cls_name!r}: explicit `schema="..."` is required '
            "(or inherit from an abstract View base)."
        )
    validate_reserved_schema(f"View {cls_name!r}", resolved)
    return resolved


class View(Table, abstract=True):
    """Typed PostgreSQL `VIEW` backed by a `pg.Select` definition in `__query__`."""

    __slots__ = ()
    __pg_is_view__: ClassVar[bool] = True
    __pg_is_materialized_view__: ClassVar[bool] = False
    __pg_updatable__: ClassVar[bool] = False
    __pg_with_data__: ClassVar[bool] = True

    @classmethod
    def __query__(cls) -> Select[object]:
        raise NotImplementedError(f"View {cls.__name__!r} must implement __query__(cls).")

    def __init_subclass__(
        cls,
        *,
        schema: str | None = None,
        abstract: bool = False,
        updatable: bool = False,
        comment: str | None = None,
        with_data: bool = True,
        **kwargs: Any,  # typing-boundary: cooperative super().__init_subclass__ forwarding
    ) -> None:
        if "name" in kwargs:
            raise SchemaLintError(
                f"{cls.__name__}: explicit `name=` overrides are forbidden; "
                "view names are derived strictly from the class name in snake_case."
            )
        object.__init_subclass__(**kwargs)
        cls._reset_class_state(
            abstract=abstract,
            read_only=not updatable,
            optimistic_lock=False,
            preserved_constraints=(),
        )
        cls.__pg_is_view__ = True
        cls.__pg_is_materialized_view__ = False
        cls.__pg_updatable__ = updatable
        cls.__pg_with_data__ = with_data
        cls.__pg_comment__ = comment
        cls.__pg_unlogged__ = False
        cls.__pg_temp_mode__ = None
        if abstract:
            cls.__pg_schema__ = schema if schema is not None else _find_view_schema(cls.__mro__)
            return
        resolved_schema = _validate_view_schema(cls.__name__, schema, cls.__mro__)
        cls.__pg_schema__ = resolved_schema
        cls.__pg_table__ = camel_to_snake(cls.__name__)
        columns, order = _build_view_columns(cls)
        cls.__pg_columns__ = columns
        cls.__pg_column_order__ = cls.__pg_own_columns__ = order
        cls.__pg_resolved_fks__ = cls.__pg_resolved_uniques__ = ()
        cls.__pg_resolved_indexes__ = cls.__pg_resolved_temporal__ = ()
        query = cls.__query__()
        if not isinstance(query, Select):
            raise SchemaLintError(
                f"View {cls.__name__!r}: __query__() must return a pg.Select, "
                f"got {type(query).__name__}."
            )
        lint_view_projection(cls.__name__, tuple(columns[n] for n in order), query)


class MaterializedView(View, abstract=True):
    """Typed PostgreSQL `MATERIALIZED VIEW` with optional indexes and `REFRESH` support."""

    __slots__ = ()
    __pg_is_materialized_view__: ClassVar[bool] = True

    def __init_subclass__(
        cls,
        *,
        schema: str | None = None,
        abstract: bool = False,
        with_data: bool = True,
        comment: str | None = None,
        **kwargs: Any,  # typing-boundary: cooperative super().__init_subclass__ forwarding
    ) -> None:
        if kwargs.pop("updatable", False):
            raise SchemaLintError(
                f"MaterializedView {cls.__name__!r}: materialized views are always read-only."
            )
        super().__init_subclass__(
            schema=schema,
            abstract=abstract,
            updatable=False,
            comment=comment,
            with_data=with_data,
            **kwargs,
        )
        cls.__pg_is_materialized_view__ = True
        if abstract:
            return
        raw_constraints = cls.__constraints__()
        for item in raw_constraints:
            if not isinstance(item, Index):
                raise SchemaLintError(
                    f"MaterializedView {cls.__name__!r}: only pg.Index constraints are allowed "
                    f"in __constraints__(), got {type(item).__name__}."
                )
        resolve_constraints(
            cls,  # ty: ignore[invalid-argument-type]
            cls.__pg_columns__,
            list(cls.__pg_column_order__),
        )


def validate_refresh_concurrently(view_cls: type[MaterializedView]) -> None:
    """Lint that `REFRESH MATERIALIZED VIEW CONCURRENTLY` has a non-partial column UNIQUE index."""
    if not any(
        idx.unique and idx.where_sql is None and not idx.exprs
        for idx in view_cls.__pg_resolved_indexes__
    ):
        raise SchemaLintError(
            f"MaterializedView {view_cls.__name__!r}: refresh(concurrently=True) requires "
            "at least one column-only pg.Index(..., unique=True) without a WHERE clause."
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
    query_sql = compile_static_select_sql(view_cls.__query__(), compile_query, search_path=schema)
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
        ddls.extend(
            RustCompiledDdl.create_index(
                _CreateIndexSpec(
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
            )
            for idx in view_cls.__pg_resolved_indexes__
        )
        kind = "materialized_view"
    else:
        ddls.append(RustCompiledDdl.create_view(schema, name, query_sql, or_replace=or_replace))
        kind = "view"
    if view_cls.__pg_comment__ is not None:
        ddls.append(RustCompiledDdl.set_comment(kind, schema, name, None, view_cls.__pg_comment__))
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

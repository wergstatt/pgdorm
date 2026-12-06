from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pgdorm._pgdorm import RustCompiledQuery, RustExpr, RustPgType
from pgdorm.model import OrderSpec, PgValue
from pgdorm.query._agg import GroupBySpec
from pgdorm.query._select import ReturningRefBase, RowLockSpec
from pgdorm.query._unnest import UnnestCompileSpec as UnnestCompileSpec

type FromTableSpec = tuple[str | None, str, str | None, bool]
type InsertParam = PgValue | tuple[str | None, str, str] | tuple[str, RustPgType]
type UpdateParam = PgValue | RustExpr
type OnConflictWireSpec = (
    tuple[Literal["do_nothing"], list[str], None]
    | tuple[
        Literal["do_update"],
        list[str],
        tuple[list[str], list[UpdateParam], list[RustPgType | str], RustExpr | None],
    ]
    | tuple[Literal["do_select"], list[str], str | None]
)
type MergeSourceSpec = (
    tuple[Literal["table"], tuple[str | None, str, bool]]
    | tuple[Literal["select"], RustCompiledQuery]
    | tuple[
        Literal["unnest"],
        tuple[list[str], list[RustPgType | str], list[list[PgValue]]],
    ]
)
type CtiStepSpec = tuple[
    str | None,
    str,
    str,
    str | None,
    list[tuple[str, PgValue, RustPgType | str]],
    list[str],
]


@dataclass(frozen=True, kw_only=True, slots=True)
class JoinCompileSpec:
    kind: str
    schema: str | None = None
    table: str = ""
    alias: str | None = None
    using_cols: list[str] | None = None
    on_pairs: list[tuple[str, str, str, str]] | None = None
    on_expr: RustExpr | None = None
    extra_filter: RustExpr | None = None
    lateral_subquery: RustCompiledQuery | None = None
    unnest: UnnestCompileSpec | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SelectCompileSpec:
    schema: str | None = None
    table: str
    columns: Sequence[tuple[str | None, str]] = ()
    distinct: Sequence[RustExpr] | None = None
    joins: Sequence[JoinCompileSpec] | None = None
    filter: RustExpr | None = None
    order_by: Sequence[OrderSpec] | None = None
    limit: int | None = None
    offset: int | None = None
    tag: str | None = None
    table_alias: str | None = None
    select_exprs: list[tuple[RustExpr, str | None]] | None = None
    group_by: Sequence[GroupBySpec] | None = None
    having: RustExpr | None = None
    qualify: RustExpr | None = None
    for_lock: RowLockSpec | None = None
    is_cte_ref: bool = False
    unnest_from: UnnestCompileSpec | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertCompileSpec:
    schema: str | None = None
    table: str
    columns: list[str]
    values: Sequence[InsertParam]
    value_types: Sequence[RustPgType | str]
    returning: Sequence[ReturningRefBase] = ()
    on_conflict: OnConflictWireSpec | None = None
    tag: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertManyCompileSpec:
    schema: str | None = None
    table: str
    columns: list[str]
    column_types: Sequence[RustPgType | str]
    column_arrays: Sequence[Sequence[PgValue]]
    returning: Sequence[ReturningRefBase] = ()
    tag: str | None = None
    column_defaults: list[tuple[list[bool], str | None] | None] | None = None
    on_conflict: OnConflictWireSpec | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertFromSelectCompileSpec:
    schema: str | None = None
    table: str
    columns: list[str]
    source: RustCompiledQuery
    returning: Sequence[ReturningRefBase] = ()
    on_conflict: OnConflictWireSpec | None = None
    tag: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class UpdateCompileSpec:
    schema: str | None = None
    table: str
    set_columns: list[str]
    set_values: Sequence[UpdateParam]
    set_types: Sequence[RustPgType | str]
    from_tables: Sequence[FromTableSpec] | None = None
    filter: RustExpr | None = None
    returning: Sequence[ReturningRefBase] | None = None
    tag: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeCompileSpec:
    target_schema: str | None = None
    target_table: str
    source: MergeSourceSpec
    on_pairs: list[tuple[str, str]]
    clauses: list[tuple[bool, str, list[tuple[str, str]]]]
    returning: Sequence[ReturningRefBase] = ()
    target_filter: RustExpr | None = None
    tag: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class LateralJsonbCompileSpec:
    parent_schema: str | None = None
    parent_table: str
    parent_cols: list[str]
    parent_key: str
    child_schema: str | None = None
    child_table: str
    child_fk: str
    json_fields: list[tuple[str, str]]
    alias: str
    child_order_by: Sequence[OrderSpec] | None = None
    parent_filter: RustExpr | None = None
    child_filter: RustExpr | None = None
    order_by: Sequence[OrderSpec] | None = None
    limit: int | None = None
    tag: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class CtiInsertCompileSpec:
    root_schema: str | None = None
    root_table: str
    root_cols: list[str]
    root_values: Sequence[InsertParam]
    root_types: Sequence[RustPgType | str]
    root_returning_cols: list[str]
    steps: list[CtiStepSpec]
    returning: Sequence[tuple[str, str]] = ()
    tag: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertSubtypeCompileSpec:
    schema: str | None = None
    table: str
    pk_name: str
    columns: list[str]
    values: Sequence[PgValue]
    value_types: Sequence[RustPgType | str]
    sub_returning_cols: list[str]
    ancestors: list[tuple[str | None, str]]
    hydrate_table: bool
    returning: Sequence[tuple[str, str]] = ()
    tag: str | None = None

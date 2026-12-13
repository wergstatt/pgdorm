from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from pgdorm._pgdorm import RustCompiledQuery, RustExpr, RustPgType
from pgdorm.enums import JoinKind, LateralJoinKind, RowLockMode, SearchOrder
from pgdorm.model import OrderSpec, PgValue
from pgdorm.query._funcs import GroupBySpec
from pgdorm.query._joins import UnnestCompileSpec
from pgdorm.query._select_cols import ReturningRefBase, RowLockSpec


@dataclass(frozen=True, kw_only=True, slots=True)
class FromTableCompileSpec:
    schema: str | None = None
    table: str
    alias: str | None = None
    is_cte_ref: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class JoinOnPairSpec:
    left_table: str
    left_col: str
    right_table: str
    right_col: str

    @classmethod
    def from_tuple(cls, pair: tuple[str, str, str, str]) -> JoinOnPairSpec:
        return cls(left_table=pair[0], left_col=pair[1], right_table=pair[2], right_col=pair[3])


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertValueSpec:
    kind: Literal["param", "currval", "param_slot", "expr"]
    value: PgValue = None
    pg_type: RustPgType | None = None
    currval_schema: str | None = None
    currval_table: str | None = None
    currval_column: str | None = None
    slot_name: str | None = None
    expr: RustExpr | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class UpdateSetSpec:
    column: str
    value: PgValue = None
    pg_type: RustPgType | None = None
    expr: RustExpr | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictCompileSpec:
    action: Literal["do_nothing", "do_update", "do_select"]
    target_columns: list[str]
    sets: Sequence[UpdateSetSpec] = ()
    where_expr: RustExpr | None = None
    lock: RowLockMode | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeSourceCompileSpec:
    kind: Literal["table", "select", "unnest"]
    schema: str | None = None
    table: str | None = None
    is_temp: bool = False
    select_query: RustCompiledQuery | None = None
    columns: list[str] = field(default_factory=list)
    column_types: Sequence[RustPgType] = ()
    column_arrays: Sequence[Sequence[PgValue]] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeAssignSpec:
    target: str
    source_col: str | None = None
    expr: RustExpr | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeClauseCompileSpec:
    kind: Literal["matched", "not_matched", "not_matched_by_source"]
    action: Literal["update", "insert", "delete", "do_nothing"]
    condition: RustExpr | None = None
    assignments: Sequence[MergeAssignSpec] = ()
    stamp_now_columns: list[str] = field(default_factory=list)


@dataclass(frozen=True, kw_only=True, slots=True)
class CteSearchSpec:
    order: SearchOrder
    by_columns: list[str]
    set_column: str


@dataclass(frozen=True, kw_only=True, slots=True)
class CteCycleSpec:
    columns: list[str]
    set_column: str
    using_column: str


@dataclass(frozen=True, kw_only=True, slots=True)
class CteCompileSpec:
    name: str
    columns: list[str] = field(default_factory=list)
    recursive: bool = False
    materialized: bool | None = None
    base: RustCompiledQuery
    recursive_step: tuple[bool, RustCompiledQuery] | None = None
    search: CteSearchSpec | None = None
    cycle: CteCycleSpec | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class CtiColBindSpec:
    name: str
    value: PgValue
    pg_type: RustPgType


@dataclass(frozen=True, kw_only=True, slots=True)
class CtiStepCompileSpec:
    schema: str | None = None
    table: str
    pk_name: str
    disc_name: str | None = None
    extra_cols: list[CtiColBindSpec]
    returning_cols: list[str]


@dataclass(frozen=True, kw_only=True, slots=True)
class _EmptyWindowSpec:
    partition_by: list[RustExpr] = field(default_factory=list)
    order_by: Sequence[OrderSpec] | None = None
    frame: None = None
    agg_order_by: Sequence[OrderSpec] | None = None
    within_group: Sequence[OrderSpec] | None = None


EMPTY_WINDOW_SPEC = _EmptyWindowSpec()
INNER_JOIN = JoinKind.INNER


@dataclass(frozen=True, kw_only=True, slots=True)
class JoinCompileSpec:
    kind: JoinKind | LateralJoinKind
    schema: str | None = None
    table: str = ""
    alias: str | None = None
    using_cols: list[str] | None = None
    on_pairs: list[JoinOnPairSpec] | None = None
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
    values: Sequence[InsertValueSpec]
    returning: Sequence[ReturningRefBase] = ()
    on_conflict: OnConflictCompileSpec | None = None
    tag: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertManyCompileSpec:
    schema: str | None = None
    table: str
    columns: list[str]
    column_types: Sequence[RustPgType]
    column_arrays: Sequence[Sequence[PgValue]]
    returning: Sequence[ReturningRefBase] = ()
    tag: str | None = None
    column_defaults: list[tuple[list[bool], str | None] | None] | None = None
    on_conflict: OnConflictCompileSpec | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertFromSelectCompileSpec:
    schema: str | None = None
    table: str
    columns: list[str]
    source: RustCompiledQuery
    returning: Sequence[ReturningRefBase] = ()
    on_conflict: OnConflictCompileSpec | None = None
    tag: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class UpdateCompileSpec:
    schema: str | None = None
    table: str
    sets: Sequence[UpdateSetSpec]
    from_tables: Sequence[FromTableCompileSpec] | None = None
    filter: RustExpr | None = None
    returning: Sequence[ReturningRefBase] | None = None
    tag: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class MergeCompileSpec:
    target_schema: str | None = None
    target_table: str
    source: MergeSourceCompileSpec
    on_pairs: list[tuple[str, str]]
    clauses: list[MergeClauseCompileSpec]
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
    use_json: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class CtiInsertCompileSpec:
    root_schema: str | None = None
    root_table: str
    root_cols: list[str]
    root_values: Sequence[InsertValueSpec]
    root_returning_cols: list[str]
    steps: list[CtiStepCompileSpec]
    returning: Sequence[tuple[str, str]] = ()
    tag: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class InsertSubtypeCompileSpec:
    schema: str | None = None
    table: str
    pk_name: str
    columns: list[str]
    values: Sequence[PgValue]
    value_types: Sequence[RustPgType]
    sub_returning_cols: list[str]
    ancestors: list[tuple[str | None, str]]
    hydrate_table: bool
    returning: Sequence[tuple[str, str]] = ()
    tag: str | None = None

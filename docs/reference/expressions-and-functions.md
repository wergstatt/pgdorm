# Expressions & Functions

Typed SQL expression builders, aggregates, grouping sets, window functions, PostgreSQL full-text search, and JSONB / SQL-JSON helpers.

See [Analytics Revenue Report](../story/11_analytics_revenue_report.md), [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md), and [Column Types & DDL](../story/04_column_types_and_ddl.md).

---

## Core Expressions & Operators

### `Expr` {#Expr}

<!-- dorm:sig pgdorm:Expr -->
```python title="signature"
class Expr[T = PgValue](ExprBase, _ExprOpsMixin[T], ValueExpr[T]):
    def alias(self, name: str) -> Self: ...
    def filter(self, predicate: Expr[bool]) -> Self: ...
    def within_group(self, *order_by: OrderSpec | _eo.Orderable) -> Self: ...
    def over(self, *, partition_by: Sequence[ExprArg] = (), order_by: Sequence[OrderSpec] = (),
        frame: WindowFrame | None = None) -> Self: ...
    def in_any(
        self, values: Sequence[T] | ParamRef[Sequence[T]] | ParamRef[list[T]] | UntypedParamRef
    ) -> Expr[bool]: ...
    def is_null(self) -> Expr[bool]: ...
    def is_not_null(self) -> Expr[bool]: ...
    def is_distinct_from(self, o: _TOp[T]) -> Expr[bool]: ...
    def is_not_distinct_from(self, o: _TOp[T]) -> Expr[bool]: ...
    def like(self, p: str) -> Expr[bool]: ...
    def not_like(self, p: str) -> Expr[bool]: ...
    def ilike(self, p: str) -> Expr[bool]: ...
    def concat(self, other: TypedOperand[T]) -> Expr[T]: ...
    def between(self, lo: TypedOperand[T], hi: TypedOperand[T]) -> Expr[bool]: ...
    def not_between(self, lo: TypedOperand[T], hi: TypedOperand[T]) -> Expr[bool]: ...
    def is_true(self) -> Expr[bool]: ...
    def is_false(self) -> Expr[bool]: ...
    def is_not_true(self) -> Expr[bool]: ...
    def is_not_false(self) -> Expr[bool]: ...
    def json_get(self, k: str | int) -> Expr[_JV]: ...
    def json_text(self, k: str | int) -> Expr[str | None]: ...
    def json_path(self, p: _Strs) -> Expr[_JV]: ...
    def json_has_key(self, key: str) -> Expr[bool]: ...
    def json_path_exists(self, jp: str) -> Expr[bool]: ...
    def not_ilike(self, p: str | ValueExpr[str]) -> Expr[bool]: ...
    def regex(self, p: str | ValueExpr[str]) -> Expr[bool]: ...
    def iregex(self, p: str | ValueExpr[str]) -> Expr[bool]: ...
    def not_regex(self, p: str | ValueExpr[str]) -> Expr[bool]: ...
    def not_iregex(self, p: str | ValueExpr[str]) -> Expr[bool]: ...
    def contained_by(self, other: ExprArg) -> Expr[bool]: ...
    def inet_contained_by(self, other: ExprArg) -> Expr[bool]: ...
    def inet_contained_by_or_eq(self, other: ExprArg) -> Expr[bool]: ...
    def inet_contains(self, other: ExprArg) -> Expr[bool]: ...
    def inet_contains_or_eq(self, other: ExprArg) -> Expr[bool]: ...
    def ltree_ancestor_of(self, other: ExprArg) -> Expr[bool]: ...
    def ltree_descendant_of(self, other: ExprArg) -> Expr[bool]: ...
    def ltree_match(self, pattern: ExprArg) -> Expr[bool]: ...
    def ltree_concat(self, other: ExprArg) -> Expr[str]: ...
    def json_path_text(self, *p: str) -> Expr[str | None]: ...
    def json_has_any_key(self, ks: _Strs) -> Expr[bool]: ...
    def json_has_all_keys(self, ks: _Strs) -> Expr[bool]: ...
    def json_delete(self, k: str | int) -> Expr[_JV]: ...
    def json_delete_path(self, p: _Strs) -> Expr[_JV]: ...
    def ts_match(self, q: str | ValueExpr[str] | ValueExpr[str | None]) -> Expr[bool]: ...
    def collate(self, collation: str) -> Expr[T]: ...
    def at_time_zone(self, tz: str | Expr[str]) -> Expr[datetime]: ...
    @overload
    def cast[R: PgValue](self, pg_type: str, *, returns: type[R]) -> Expr[R]: ...
    @overload
    def cast(self, pg_type: str, *, returns: None = None) -> Expr[PgValue]: ...
```
<!-- /dorm:sig -->

Typed SQL expression node backed by `RustExpr`. Supports Python comparison (`==`, `!=`, `<`, `<=`, `>`, `>=`), arithmetic (`+`, `-`, `*`, `/`), boolean (`&`, `|`, `~`), aliasing (`.alias(...)`), ordering, and `.over(...)` window clauses. `.in_any(...)` compiles to constant-shape `= ANY($1)`.

### `OrderSpec` {#OrderSpec}

<!-- dorm:sig pgdorm.typing:OrderSpec -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class OrderSpec:
    column: str
    descending: bool = False
    nulls_first: bool = False
    nulls_last: bool = False
    table: str | None = None
    expr: RustExpr | None = None
```
<!-- /dorm:sig -->

Ordering specification produced by `.asc(...)` or `.desc(...)` on a `Col` or `Expr`, passed to `Select.order_by(...)`, `Index(...)`, or window/aggregate `order_by=`.

### `ParamRef` {#ParamRef}

<!-- dorm:sig pgdorm.typing:ParamRef -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ParamRef[T = PgValue](ParamRefBase, ValueExpr[T]): ...
```
<!-- /dorm:sig -->

Named typed parameter placeholder returned by `param(...)` for use with `prepare(...)`.

### `param` {#param}

<!-- dorm:sig pgdorm:param -->
```python title="signature"
@overload
def param[T](name: str, py_type: TypeForm[T], *, pg_type: str | None = None) -> ParamRef[T]: ...

@overload
def param(name: str, py_type: None = None, *, pg_type: str | None = None) -> UntypedParamRef: ...
```

Used in: [Prepared Queries](../guide/prepared-queries.md)
<!-- /dorm:sig -->

Declares a named bind parameter placeholder for `prepare(...)`.

### `lit` {#lit}

<!-- dorm:sig pgdorm:lit -->
```python title="signature"
def lit[T: PgValue](value: T, pg_type: str | None = None) -> Expr[T]: ...
```

Used in: [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md) · +2 more
<!-- /dorm:sig -->

Wraps a Python value as a bound SQL expression parameter.

### `col_ref` {#col_ref}

<!-- dorm:sig pgdorm:col_ref -->
```python title="signature"
@overload
def col_ref[R: PgValue](name: str, *, table: str | None = None, returns: type[R]) -> Expr[R]: ...

@overload
def col_ref(name: str, *, table: str | None = None, returns: None = None) -> Expr[PgValue]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md)
<!-- /dorm:sig -->

Constructs an explicit column reference expression (e.g., referencing a CTE or lateral alias column by name).

### `func` {#func}

<!-- dorm:sig pgdorm:func -->
```python title="signature"
@overload
def func[R: PgValue](
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: Sequence[OrderSpec] = (),
    returns: type[R],
) -> Expr[R]: ...

@overload
def func(
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: Sequence[OrderSpec] = (),
    returns: None = None,
) -> Expr[PgValue]: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · +4 more
<!-- /dorm:sig -->

Helper for calling arbitrary PostgreSQL SQL functions (e.g., `pg.func("lower", Guest.email)`, `pg.func("date_trunc", "day", Booking.created_at)`).

### `cast` {#cast}

<!-- dorm:sig pgdorm:cast -->
```python title="signature"
@overload
def cast[R: PgValue](
    value: ColBase | ExprBase | PgValue, pg_type: str, *, returns: type[R]
) -> Expr[R]: ...

@overload
def cast(
    value: ColBase | ExprBase | PgValue, pg_type: str, *, returns: None = None
) -> Expr[PgValue]: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits `cast(<expr> AS <pg_type>)`, where `pg_type` is a SQL type name string (e.g., `"INTEGER"`, `"NUMERIC(10, 2)"`).

### `case` {#case}

<!-- dorm:sig pgdorm:case -->
```python title="signature"
@overload
def case[R: PgValue](
    *whens: tuple[Expr[bool], TypedOperand[R]], else_: TypedOperand[R], pg_type: str | None = None
) -> Expr[R]: ...

@overload
def case[R: PgValue](
    *whens: tuple[Expr[bool], TypedOperand[R]], else_: UnsetType = UNSET, pg_type: str | None = None
) -> Expr[R | None]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Emits a SQL `CASE WHEN ... THEN ... ELSE ... END` expression.

### `extract` {#extract}

<!-- dorm:sig pgdorm:extract -->
```python title="signature"
def extract(field: ExtractField, source: ColBase | ExprBase | PgValue) -> Expr[Decimal]: ...
```
<!-- /dorm:sig -->

Emits `extract(<field> FROM <source>)`.

### `now` {#now}

<!-- dorm:sig pgdorm:now -->
```python title="signature"
def now() -> ServerDefaultExpr[datetime]: ...
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Emits PostgreSQL `now()` returning `TIMESTAMPTZ`.

### `tuple_` {#tuple_}

<!-- dorm:sig pgdorm:tuple_ -->
```python title="signature"
@overload
def tuple_[T1: PgValue, T2: PgValue](
    c1: Col[T1] | Expr[T1], c2: Col[T2] | Expr[T2], /
) -> Expr[tuple[T1, T2]]: ...

@overload
def tuple_[T1: PgValue, T2: PgValue, T3: PgValue](
    c1: Col[T1] | Expr[T1], c2: Col[T2] | Expr[T2], c3: Col[T3] | Expr[T3], /
) -> Expr[tuple[T1, T2, T3]]: ...

@overload
def tuple_[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
    c1: Col[T1] | Expr[T1],
    c2: Col[T2] | Expr[T2],
    c3: Col[T3] | Expr[T3],
    c4: Col[T4] | Expr[T4],
    /,
) -> Expr[tuple[T1, T2, T3, T4]]: ...

@overload
def tuple_(
    first: ColBase | ExprBase, second: ColBase | ExprBase, *rest: ColBase | ExprBase
) -> Expr[tuple[PgValue, ...]]: ...
```

Used in: [Ch. 9 — The Endless Guest List](../story/09_keyset_pagination_plans.md) · [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Builds a SQL row-value tuple `(a, b, ...)` for keyset pagination comparisons (`tuple_(Booking.created_at, Booking.booking_id) > (last_ts, last_id)`). See [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

### `and_` {#and_}

<!-- dorm:sig pgdorm:and_ -->
```python title="signature"
@overload
def and_(first: Expr[bool], /, *rest: Expr[bool] | None) -> Expr[bool]: ...

@overload
def and_(*exprs: Expr[bool] | None) -> Expr[bool] | None: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Combines boolean expressions with SQL `AND`.

### `or_` {#or_}

<!-- dorm:sig pgdorm:or_ -->
```python title="signature"
@overload
def or_(first: Expr[bool], /, *rest: Expr[bool] | None) -> Expr[bool]: ...

@overload
def or_(*exprs: Expr[bool] | None) -> Expr[bool] | None: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Combines boolean expressions with SQL `OR`.

### `coalesce` {#coalesce}

<!-- dorm:sig pgdorm:coalesce -->
```python title="signature"
def coalesce[T: PgValue](
    first: ValueExpr[T | None] | ValueExpr[T], *rest: TypedOperand[T]
) -> Expr[T]: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Emits `coalesce(arg1, arg2, ...)`.

### `nullif` {#nullif}

<!-- dorm:sig pgdorm:nullif -->
```python title="signature"
def nullif[T: PgValue](a: ValueExpr[T] | ValueExpr[T | None], b: TypedOperand[T]) -> Expr[T | None]: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Emits `nullif(a, b)`.

### `greatest` {#greatest}

<!-- dorm:sig pgdorm:greatest -->
```python title="signature"
def greatest[T: PgValue](first: ValueExpr[T] | T, *rest: TypedOperand[T]) -> Expr[T]: ...
```

Used in: [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md)
<!-- /dorm:sig -->

Emits `greatest(arg1, arg2, ...)`.

### `least` {#least}

<!-- dorm:sig pgdorm:least -->
```python title="signature"
def least[T: PgValue](first: ValueExpr[T] | T, *rest: TypedOperand[T]) -> Expr[T]: ...
```

Used in: [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md)
<!-- /dorm:sig -->

Emits `least(arg1, arg2, ...)`.

---

## Aggregates & Grouping Sets

### `count` {#count}

<!-- dorm:sig pgdorm:count -->
```python title="signature"
def count(
    col: ColBase | ExprBase | None = None,
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[int]: ...
```

Used in: [Ch. 13 — The Nightly Feed](../story/13_staging_and_merge_import.md) · [Ch. 15 — A Million Door Scans](../story/15_partitioning_door_events.md) · [Ch. 17 — ETL, Lakehouse & Reverse ETL](../story/17_arrow_duckdb_lakehouse.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · +1 more
<!-- /dorm:sig -->

Emits `count(*)` (when `col is None`) or `count([DISTINCT] <col>) [FILTER (WHERE <filter>)]`.

### `sum` {#sum}

<!-- dorm:sig pgdorm:sum -->
```python title="signature"
@overload
def sum(
    col: Col[Decimal] | Expr[Decimal],
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[Decimal | None]: ...

@overload
def sum(
    col: Col[int] | Expr[int],
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[int | Decimal | None]: ...

@overload
def sum(
    col: Col[float] | Expr[float],
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[float | None]: ...

@overload
def sum(
    col: ColBase | ExprBase,
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[PgValue]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits `sum([DISTINCT] <col>)`.

### `avg` {#avg}

<!-- dorm:sig pgdorm:avg -->
```python title="signature"
def avg(
    col: ColBase | ExprBase,
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[Decimal | None]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `avg([DISTINCT] <col>)`.

### `min` {#min}

<!-- dorm:sig pgdorm:min -->
```python title="signature"
def min[T: PgValue](col: ValueExpr[T], *, filter: Expr[bool] | None = None) -> Expr[T | None]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `min(<col>)`.

### `max` {#max}

<!-- dorm:sig pgdorm:max -->
```python title="signature"
def max[T: PgValue](col: ValueExpr[T], *, filter: Expr[bool] | None = None) -> Expr[T | None]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `max(<col>)`.

### `array_agg` {#array_agg}

<!-- dorm:sig pgdorm:array_agg -->
```python title="signature"
def array_agg[T: PgValue](
    expr: ValueExpr[T],
    *,
    distinct: bool = False,
    order_by: Sequence[OrderSpec] = (),
    filter: Expr[bool] | None = None,
) -> Expr[list[T] | None]: ...
```
<!-- /dorm:sig -->

Emits `array_agg([DISTINCT] <expr> [ORDER BY ...]) [FILTER (WHERE ...)]`.

### `string_agg` {#string_agg}

<!-- dorm:sig pgdorm:string_agg -->
```python title="signature"
def string_agg(
    expr: ValueExpr[str] | ValueExpr[str | None],
    sep: str | ValueExpr[str],
    *,
    distinct: bool = False,
    order_by: Sequence[OrderSpec] = (),
    filter: Expr[bool] | None = None,
) -> Expr[str | None]: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `string_agg([DISTINCT] <expr>, <sep> [ORDER BY ...]) [FILTER (WHERE ...)]`.

### `jsonb_agg` {#jsonb_agg}

<!-- dorm:sig pgdorm:jsonb_agg -->
```python title="signature"
def jsonb_agg(
    expr: ExprArg,
    *,
    distinct: bool = False,
    order_by: Sequence[OrderSpec] = (),
    filter: Expr[bool] | None = None,
) -> Expr[JsonValue | None]: ...
```
<!-- /dorm:sig -->

Emits `jsonb_agg([DISTINCT] <expr> [ORDER BY ...]) [FILTER (WHERE ...)]`.

### `bool_and` {#bool_and}

<!-- dorm:sig pgdorm:bool_and -->
```python title="signature"
def bool_and(
    expr: ValueExpr[bool] | ValueExpr[bool | None], *, filter: Expr[bool] | None = None
) -> Expr[bool | None]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `bool_and(<expr>) [FILTER (WHERE ...)]`.

### `bool_or` {#bool_or}

<!-- dorm:sig pgdorm:bool_or -->
```python title="signature"
def bool_or(
    expr: ValueExpr[bool] | ValueExpr[bool | None], *, filter: Expr[bool] | None = None
) -> Expr[bool | None]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `bool_or(<expr>) [FILTER (WHERE ...)]`.

### `percentile_cont` {#percentile_cont}

<!-- dorm:sig pgdorm:percentile_cont -->
```python title="signature"
def percentile_cont(
    fraction: float | ValueExpr[float],
    *,
    order_by: OrderSpec | ColBase | Sequence[OrderSpec | ColBase],
) -> Expr[float | None]: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits the ordered-set aggregate `percentile_cont(<fraction>) WITHIN GROUP (ORDER BY ...)`.

### `percentile_disc` {#percentile_disc}

<!-- dorm:sig pgdorm:percentile_disc -->
```python title="signature"
def percentile_disc[T: PgValue](
    fraction: float | ValueExpr[float],
    *,
    order_by: OrderSpec | ColBase | Sequence[OrderSpec | ColBase],
) -> Expr[T | None]: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits the ordered-set aggregate `percentile_disc(<fraction>) WITHIN GROUP (ORDER BY ...)`.

### `rollup` {#rollup}

<!-- dorm:sig pgdorm:rollup -->
```python title="signature"
def rollup(first: ColBase | ExprBase, *rest: ColBase | ExprBase) -> GroupBySpec: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md)
<!-- /dorm:sig -->

Produces a `ROLLUP(...)` grouping specification for `Select.group_by(...)`. See [Analytics Revenue Report](../story/11_analytics_revenue_report.md).

### `cube` {#cube}

<!-- dorm:sig pgdorm:cube -->
```python title="signature"
def cube(first: ColBase | ExprBase, *rest: ColBase | ExprBase) -> GroupBySpec: ...
```
<!-- /dorm:sig -->

Produces a `CUBE(...)` grouping specification for `Select.group_by(...)`.

### `grouping_sets` {#grouping_sets}

<!-- dorm:sig pgdorm:grouping_sets -->
```python title="signature"
def grouping_sets(*sets: Sequence[ColBase | ExprBase]) -> GroupBySpec: ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Produces a `GROUPING SETS ((...), ...)` specification for `Select.group_by(...)`.

### `grouping` {#grouping}

<!-- dorm:sig pgdorm:grouping -->
```python title="signature"
def grouping(first: ColBase | ExprBase, *rest: ColBase | ExprBase) -> Expr[int]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md)
<!-- /dorm:sig -->

Emits PostgreSQL `grouping(...)` bitmask expression for distinguishing subtotal rows.

### `GroupBySpec` {#GroupBySpec}

<!-- dorm:sig pgdorm.typing:GroupBySpec -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class GroupBySpec:
    kind: GroupByKind
    sets: tuple[tuple[RustExpr, ...], ...]
```
<!-- /dorm:sig -->

Structured grouping-set specification returned by `rollup(...)`, `cube(...)`, and `grouping_sets(...)`.

---

## Window Functions & Frames

### `row_number` {#row_number}

<!-- dorm:sig pgdorm:row_number -->
```python title="signature"
def row_number() -> Expr[int]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `row_number()`. Chain with `.over(...)`.

### `rank` {#rank}

<!-- dorm:sig pgdorm:rank -->
```python title="signature"
def rank() -> Expr[int]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `rank()`. Chain with `.over(...)`.

### `dense_rank` {#dense_rank}

<!-- dorm:sig pgdorm:dense_rank -->
```python title="signature"
def dense_rank() -> Expr[int]: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits `dense_rank()`. Chain with `.over(...)`.

### `lag` {#lag}

<!-- dorm:sig pgdorm:lag -->
```python title="signature"
def lag[T: PgValue](
    col: ValueExpr[T],
    offset: int | None = None,
    default: TypedOperand[T] | None = None,
) -> Expr[T | None]: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits `lag(<expr>, <offset>, <default>)`. Chain with `.over(...)`.

### `lead` {#lead}

<!-- dorm:sig pgdorm:lead -->
```python title="signature"
def lead[T: PgValue](
    col: ValueExpr[T],
    offset: int | None = None,
    default: TypedOperand[T] | None = None,
) -> Expr[T | None]: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits `lead(<expr>, <offset>, <default>)`. Chain with `.over(...)`.

### `first_value` {#first_value}

<!-- dorm:sig pgdorm:first_value -->
```python title="signature"
def first_value[T: PgValue](col: ValueExpr[T]) -> Expr[T | None]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `first_value(<expr>)`. Chain with `.over(...)`.

### `last_value` {#last_value}

<!-- dorm:sig pgdorm:last_value -->
```python title="signature"
def last_value[T: PgValue](col: ValueExpr[T]) -> Expr[T | None]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `last_value(<expr>)`. Chain with `.over(...)`.

### `WindowFrame` {#WindowFrame}

<!-- dorm:sig pgdorm.typing:WindowFrame -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class WindowFrame:
    units: FrameUnits = FrameUnits.ROWS
    start: FrameBound = FrameBoundKind.UNBOUNDED_PRECEDING
    end: FrameBound | None = FrameBoundKind.CURRENT_ROW
```
<!-- /dorm:sig -->

Window frame clause passed to `Expr.over(frame=...)`.

### `FrameUnits` {#FrameUnits}

<!-- dorm:sig pgdorm.typing:FrameUnits -->
```python title="signature"
class FrameUnits(StrEnum):
    ROWS = "rows"
    RANGE = "range"
    GROUPS = "groups"
```
<!-- /dorm:sig -->

Window frame mode (`ROWS`, `RANGE`, or `GROUPS`).

### `FrameBound` {#FrameBound}

<!-- dorm:sig pgdorm.typing:FrameBound -->
```python title="signature"
type FrameBound = FrameBoundKind | tuple[int, FrameOffsetDir]
```
<!-- /dorm:sig -->

Start or end boundary of a `WindowFrame`.

### `rows_between` {#rows_between}

<!-- dorm:sig pgdorm:rows_between -->
```python title="signature"
def rows_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Constructs a `ROWS BETWEEN <start> AND <end>` window frame.

### `range_between` {#range_between}

<!-- dorm:sig pgdorm:range_between -->
```python title="signature"
def range_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Constructs a `RANGE BETWEEN <start> AND <end>` window frame.

### `groups_between` {#groups_between}

<!-- dorm:sig pgdorm:groups_between -->
```python title="signature"
def groups_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame: ...
```
<!-- /dorm:sig -->

Constructs a `GROUPS BETWEEN <start> AND <end>` window frame.

---

## Full-Text Search

### `to_tsvector` {#to_tsvector}

<!-- dorm:sig pgdorm:to_tsvector -->
```python title="signature"
def to_tsvector(document: ExprArg, *, config: str | None = None) -> Expr[str]: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md) · [5 · Wire Hydration & JSON Modes](../story/field_notes_wire_and_json.md)
<!-- /dorm:sig -->

Emits `to_tsvector([<config>, ]<document>)`.

### `to_tsquery` {#to_tsquery}

<!-- dorm:sig pgdorm:to_tsquery -->
```python title="signature"
def to_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]: ...
```
<!-- /dorm:sig -->

Emits `to_tsquery([<config>, ]<query>)`.

### `plainto_tsquery` {#plainto_tsquery}

<!-- dorm:sig pgdorm:plainto_tsquery -->
```python title="signature"
def plainto_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `plainto_tsquery([<config>, ]<query>)`.

### `phraseto_tsquery` {#phraseto_tsquery}

<!-- dorm:sig pgdorm:phraseto_tsquery -->
```python title="signature"
def phraseto_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `phraseto_tsquery([<config>, ]<query>)`.

### `websearch_to_tsquery` {#websearch_to_tsquery}

<!-- dorm:sig pgdorm:websearch_to_tsquery -->
```python title="signature"
def websearch_to_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md) · [5 · Wire Hydration & JSON Modes](../story/field_notes_wire_and_json.md)
<!-- /dorm:sig -->

Emits `websearch_to_tsquery([<config>, ]<query>)`.

### `ts_rank` {#ts_rank}

<!-- dorm:sig pgdorm:ts_rank -->
```python title="signature"
def ts_rank(vector: ExprArg, query: ExprArg) -> Expr[float]: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md) · [5 · Wire Hydration & JSON Modes](../story/field_notes_wire_and_json.md)
<!-- /dorm:sig -->

Emits `ts_rank(<vector>, <query>)`.

### `ts_rank_cd` {#ts_rank_cd}

<!-- dorm:sig pgdorm:ts_rank_cd -->
```python title="signature"
def ts_rank_cd(vector: ExprArg, query: ExprArg) -> Expr[float]: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `ts_rank_cd(<vector>, <query>)` (cover-density ranking).

---

## JSONB & SQL/JSON Helpers

### `jsonb_path_exists` {#jsonb_path_exists}

<!-- dorm:sig pgdorm:jsonb_path_exists -->
```python title="signature"
def jsonb_path_exists(
    target: ExprArg,
    path: str | ExprArg,
    *,
    vars: Mapping[str, JsonValue] | ExprBase | None = None,
    silent: bool | Expr[bool] | None = None,
) -> Expr[bool]: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md) · [5 · Wire Hydration & JSON Modes](../story/field_notes_wire_and_json.md)
<!-- /dorm:sig -->

Emits `jsonb_path_exists(<target>, <path>[, <vars>[, <silent>]])`.

### `jsonb_path_match` {#jsonb_path_match}

<!-- dorm:sig pgdorm:jsonb_path_match -->
```python title="signature"
def jsonb_path_match(
    target: ExprArg,
    path: str | ExprArg,
    *,
    vars: Mapping[str, JsonValue] | ExprBase | None = None,
    silent: bool | Expr[bool] | None = None,
) -> Expr[bool]: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `jsonb_path_match(<target>, <path>[, <vars>[, <silent>]])`.

### `jsonb_path_query_array` {#jsonb_path_query_array}

<!-- dorm:sig pgdorm:jsonb_path_query_array -->
```python title="signature"
def jsonb_path_query_array(
    target: ExprArg,
    path: str | ExprArg,
    *,
    vars: Mapping[str, JsonValue] | ExprBase | None = None,
    silent: bool | Expr[bool] | None = None,
) -> Expr[list[JsonValue]]: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `jsonb_path_query_array(<target>, <path>[, <vars>[, <silent>]])`.

### `jsonb_path_query_first` {#jsonb_path_query_first}

<!-- dorm:sig pgdorm:jsonb_path_query_first -->
```python title="signature"
def jsonb_path_query_first(
    target: ExprArg,
    path: str | ExprArg,
    *,
    vars: Mapping[str, JsonValue] | ExprBase | None = None,
    silent: bool | Expr[bool] | None = None,
) -> Expr[JsonValue | None]: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `jsonb_path_query_first(<target>, <path>[, <vars>[, <silent>]])`.

### `table_row` {#table_row}

<!-- dorm:sig pgdorm:table_row -->
```python title="signature"
def table_row(target: TableRef) -> Expr[JsonObject]: ...
```
<!-- /dorm:sig -->

References a whole-row composite value (`<table>`) for use with `row_to_json(...)` or `to_jsonb(...)`.

### `row_to_json` {#row_to_json}

<!-- dorm:sig pgdorm:row_to_json -->
```python title="signature"
def row_to_json(target: type[Table] | TableAlias | ExprArg) -> Expr[JsonObject]: ...
```
<!-- /dorm:sig -->

Emits `row_to_json(<target>)`.

### `to_jsonb` {#to_jsonb}

<!-- dorm:sig pgdorm:to_jsonb -->
```python title="signature"
def to_jsonb(target: type[Table] | TableAlias | ExprArg) -> Expr[JsonValue]: ...
```
<!-- /dorm:sig -->

Emits `to_jsonb(<target>)`.

### `json_object` {#json_object}

<!-- dorm:sig pgdorm:json_object -->
```python title="signature"
def json_object(**fields: ExprArg) -> Expr[JsonObject]: ...
```
<!-- /dorm:sig -->

Emits SQL/JSON `json_build_object(k1, v1, ...)` from keyword pairs.

### `scalar` {#scalar}

<!-- dorm:sig pgdorm:scalar -->
```python title="signature"
def scalar[RetT](sub: Select[RetT], *, pg_type: str | None = None) -> ScalarExpr[PgValue]: ...
```
<!-- /dorm:sig -->

Wrap a single-column `Select` query as a typed scalar subquery expression.

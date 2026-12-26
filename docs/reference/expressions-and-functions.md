# Expressions & Functions

Typed SQL expression builders, aggregates, grouping sets, window functions, PostgreSQL full-text search, and JSONB / SQL-JSON helpers.

See [Analytics Revenue Report](../story/11_analytics_revenue_report.md), [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md), and [Column Types & DDL](../story/04_column_types_and_ddl.md).

---

## Core Expressions & Operators

### `Expr` {#Expr}

<!-- dorm:sig pgdorm:Expr -->
```python title="signature"
class Expr[T = PgValue](_c.ExprBase, _ExprOpsMixin[T], _eo.ValueExpr[T]):
    def alias(self, name: str) -> AliasedExpr[T]: ...
    def filter(self, predicate: _M[bool]) -> Self: ...
    def within_group(self, *order_by: _eo.OrderSpec | _eo.Orderable) -> Self: ...
    def over(
        self, *, partition_by: _c.PartitionByArg = (), order_by: _c.OrderByArg = (),
        frame: _eo.WindowFrame | None = None,
    ) -> Self: ...
    def in_any(self, values: _eo.InAnyArg[T]) -> _EB: ...
    def ne_all(self, values: Sequence[T]) -> _EB: ...
    def is_null(self) -> _EB: ...
    def is_not_null(self) -> _EB: ...
    def is_distinct_from(self, o: _TOp[T]) -> _EB: ...
    def is_not_distinct_from(self, o: _TOp[T]) -> _EB: ...
    def like(self, p: str | _VE[str]) -> _EB: ...
    def not_like(self, p: str | _VE[str]) -> _EB: ...
    def ilike(self, p: str | _VE[str]) -> _EB: ...
    def concat(self, other: _TOp[T]) -> _E[T]: ...
    def between(self, lo: _TOp[T], hi: _TOp[T]) -> _EB: ...
    def not_between(self, lo: _TOp[T], hi: _TOp[T]) -> _EB: ...
    def is_true(self) -> _EB: ...
    def is_false(self) -> _EB: ...
    def is_not_true(self) -> _EB: ...
    def is_not_false(self) -> _EB: ...
    def not_ilike(self, p: str | _VE[str]) -> _EB: ...
    def regex(self, p: str | _VE[str]) -> _EB: ...
    def iregex(self, p: str | _VE[str]) -> _EB: ...
    def not_regex(self, p: str | _VE[str]) -> _EB: ...
    def not_iregex(self, p: str | _VE[str]) -> _EB: ...
    def startswith(self: _MOpt[str], prefix: str, *, case_sensitive: bool = True) -> _EB: ...
    def endswith(self: _MOpt[str], suffix: str, *, case_sensitive: bool = True) -> _EB: ...
    def like_template(self: _MOpt[str], template: Template) -> _EB: ...
    def ilike_template(self: _MOpt[str], template: Template) -> _EB: ...
    def overlaps(self, other: _TOp[T]) -> _EB: ...
    def array_append[E](self: _MOpt[_L[E]], elem: _TOp[E]) -> _E[_L[E]]: ...
    def array_prepend[E](self: _MOpt[_L[E]], elem: _TOp[E]) -> _E[_L[E]]: ...
    @overload
    def array_cat[E](self: _M[_L[E]], other: _Op[_L[E]]) -> _E[_L[E]]: ...
    @overload
    def array_cat[E](self: _M[_LN[E]], other: _TOp[_L[E]]) -> _E[_L[E]]: ...
    @overload
    def array_cat[E](self: _M[_LN[E]], other: _VE[_LN[E]]) -> _E[_LN[E]]: ...
    @overload
    def array_remove[E](self: _M[_L[E]], elem: _TOp[E]) -> _E[_L[E]]: ...
    @overload
    def array_remove[E](self: _M[_LN[E]], elem: _TOp[E]) -> _E[_LN[E]]: ...
    @overload
    def array_replace[E](self: _M[_L[E]], old: _TOp[E], new: _TOp[E]) -> _E[_L[E]]: ...
    @overload
    def array_replace[E](self: _M[_LN[E]], old: _TOp[E], new: _TOp[E]) -> _E[_LN[E]]: ...
    @overload
    def contains(self: _MOpt[str], other: str, *, case_sensitive: bool = True) -> _EB: ...
    @overload
    def contains(self, other: _A) -> _EB: ...
    def contained_by(self, other: _A) -> _EB: ...
    def inet_contained_by(self, other: _A) -> _EB: ...
    def inet_contained_by_or_eq(self, other: _A) -> _EB: ...
    def inet_contains(self, other: _A) -> _EB: ...
    def inet_contains_or_eq(self, other: _A) -> _EB: ...
    def ltree_ancestor_of(self, o: _A) -> _EB: ...
    def ltree_descendant_of(self, o: _A) -> _EB: ...
    def ltree_match(self, p: _A) -> _EB: ...
    def ltree_concat(self, o: _A) -> _E[str]: ...
    def ts_match(self, q: _eo.TsArg) -> _EB: ...
    def json_get(self, k: _JK) -> _E[_eo.JsonVal]: ...
    def json_text(self, k: _JK) -> _E[str | None]: ...
    def json_contains(self, v: object) -> _EB: ...
    def json_has_key(self, k: _eo.JsonStrKey) -> _EB: ...
    def json_has_any_key(self, ks: _eo.StrSeq) -> _EB: ...
    def json_has_all_keys(self, ks: _eo.StrSeq) -> _EB: ...
    def op[R = PgValue](self, operator: InfixOp[R], rhs: _A) -> _E[R]: ...
    def collate(self, collation: str) -> _E[T]: ...
    def at_time_zone(self, tz: str | _E[str]) -> _E[datetime]: ...
    @overload
    def cast[R: PgValue](self, pg_type: str | CustomType, *, returns: type[R]) -> _E[R]: ...
    @overload
    def cast[R: PgValue](self, pg_type: TypeForm[R]) -> _E[R]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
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

### `escape_like` {#escape_like}

<!-- dorm:sig pgdorm:escape_like -->
```python title="signature"
def escape_like(text: str, *, escape: str = "\\") -> str: ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Escapes `%`, `_`, and the escape character (`\` by default) in user-supplied strings before embedding them in a PostgreSQL `LIKE` / `ILIKE` pattern. Used automatically by `Col.startswith(...)`, `Col.endswith(...)`, and string `Col.contains(...)`.

### `concat_template` {#concat_template}

<!-- dorm:sig pgdorm:concat_template -->
```python title="signature"
def concat_template(template: Template) -> _m.Expr[str]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Compiles a PEP 750 template literal (`t"..."`) into a parameterized PostgreSQL string concatenation expression (`||`), binding interpolated Python values and SQL expressions safely without string interpolation. Pairs with `Col.like_template(t"...")` and `Col.ilike_template(t"...")`.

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
def param[T](name: str, py_type: TypeForm[T], *, pg_type: str | None = None) -> ParamRef[T]: ...
```

Used in: [Prepared Queries](../guide/prepared-queries.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Declares a named bind parameter placeholder for `prepare(...)`.

### `lit` {#lit}

<!-- dorm:sig pgdorm:lit -->
```python title="signature"
def lit[T: PgValue](value: T, pg_type: str | CustomType | TypeFormLike | None = None) -> Expr[T]: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · +6 more
<!-- /dorm:sig -->

Wraps a Python value as a bound SQL expression parameter.

### `func` {#func}

<!-- dorm:sig pgdorm:func -->
```python title="signature"
def func[R: PgValue = PgValue](
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: OrderByArg = (),
    returns: type[R] | None = None,
) -> Expr[R]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · +6 more
<!-- /dorm:sig -->

Helper for calling arbitrary PostgreSQL SQL functions (e.g., `pgd.func("lower", Guest.email)`, `pgd.func("date_trunc", "day", Booking.created_at)`).

### `cast` {#cast}

<!-- dorm:sig pgdorm:cast -->
```python title="signature"
@overload
def cast[R: PgValue](
    value: ColBase | ExprBase | PgValue, pg_type: str | CustomType, *, returns: type[R]
) -> Expr[R]: ...

@overload
def cast[R: PgValue](value: ColBase | ExprBase | PgValue, pg_type: TypeForm[R]) -> Expr[R]: ...
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits `cast(<expr> AS <pg_type>)`. Pass a direct Python type (e.g., `pgd.cast(expr, int)`), or a SQL type name string / `CustomType` (e.g., `"INTEGER"`, `"NUMERIC(10, 2)"`) with a required `returns=` Python type.

### `case` {#case}

<!-- dorm:sig pgdorm:case -->
```python title="signature"
@overload
def case[R: PgValue](
    *whens: tuple[BoolPredicate, ValueExpr[R]],
    else_: UnsetType | None = UNSET,
    pg_type: str | CustomType | TypeFormLike | None = None,
) -> Expr[R | None]: ...

@overload
def case[R: PgValue](
    *whens: tuple[BoolPredicate, TypedOperand[R]],
    else_: UnsetType | None = UNSET,
    pg_type: str | CustomType | TypeFormLike | None = None,
) -> Expr[R | None]: ...

@overload
def case[R: PgValue](
    *whens: tuple[BoolPredicate, TypedOperand[R]],
    else_: TypedOperand[R],
    pg_type: str | CustomType | TypeFormLike | None = None,
) -> Expr[R]: ...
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

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Emits PostgreSQL `now()` returning `TIMESTAMPTZ`.

### `tuple_` {#tuple_}

<!-- dorm:sig pgdorm:tuple_ -->
```python title="signature"
@overload
def tuple_[T1: PgValue, T2: PgValue](
    c1: _TupleItem[T1], c2: _TupleItem[T2], /
) -> Expr[tuple[T1, T2]]: ...

@overload
def tuple_[T1: PgValue, T2: PgValue, T3: PgValue](
    c1: _TupleItem[T1], c2: _TupleItem[T2], c3: _TupleItem[T3], /
) -> Expr[tuple[T1, T2, T3]]: ...

@overload
def tuple_[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
    c1: _TupleItem[T1],
    c2: _TupleItem[T2],
    c3: _TupleItem[T3],
    c4: _TupleItem[T4],
    /,
) -> Expr[tuple[T1, T2, T3, T4]]: ...

@overload
def tuple_(
    first: _TupleOperand, second: _TupleOperand, *rest: _TupleOperand
) -> Expr[tuple[PgValue, ...]]: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Builds a SQL row-value tuple `(a, b, ...)` for keyset pagination comparisons (`tuple_(Booking.created_at, Booking.booking_id) > (last_ts, last_id)`). See [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

### `and_` {#and_}

<!-- dorm:sig pgdorm:and_ -->
```python title="signature"
@overload
def and_(first: _ExprOpsMixin[bool], /, *rest: _ExprOpsMixin[bool] | None) -> Expr[bool]: ...

@overload
def and_(*exprs: _ExprOpsMixin[bool] | None) -> Expr[bool] | None: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Combines boolean expressions with SQL `AND`.

### `or_` {#or_}

<!-- dorm:sig pgdorm:or_ -->
```python title="signature"
@overload
def or_(first: _ExprOpsMixin[bool], /, *rest: _ExprOpsMixin[bool] | None) -> Expr[bool]: ...

@overload
def or_(*exprs: _ExprOpsMixin[bool] | None) -> Expr[bool] | None: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Combines boolean expressions with SQL `OR`.

### `coalesce` {#coalesce}

<!-- dorm:sig pgdorm:coalesce -->
```python title="signature"
@overload
def coalesce[T: PgValue](
    first: ValueExpr[T | None] | ValueExpr[T],
    *rest: TypedOperand[T],
) -> Expr[T]: ...

@overload
def coalesce[T: PgValue](first: None, *rest: TypedOperand[T]) -> Expr[T]: ...

@overload
def coalesce[T: PgValue](
    first: TypedOperand[T] | None,
    *rest: TypedOperand[T],
) -> Expr[T]: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md) · +1 more
<!-- /dorm:sig -->

Emits `coalesce(arg1, arg2, ...)`.

### `nullif` {#nullif}

<!-- dorm:sig pgdorm:nullif -->
```python title="signature"
@overload
def nullif(a: None, b: None) -> Expr[None]: ...

@overload
def nullif[T: PgValue](
    a: ValueExpr[T] | ValueExpr[T | None],
    b: TypedOperand[T] | ValueExpr[T | None] | None,
) -> Expr[T | None]: ...

@overload
def nullif[T: PgValue](
    a: TypedOperand[T] | ValueExpr[T | None] | None,
    b: TypedOperand[T] | ValueExpr[T | None] | None,
) -> Expr[T | None]: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Emits `nullif(a, b)`.

### `greatest` {#greatest}

<!-- dorm:sig pgdorm:greatest -->
```python title="signature"
@overload
def greatest[T: PgValue](
    first: ValueExpr[T | None] | ValueExpr[T],
    *rest: TypedOperand[T],
) -> Expr[T]: ...

@overload
def greatest[T: PgValue](first: None, *rest: TypedOperand[T]) -> Expr[T]: ...

@overload
def greatest[T: PgValue](
    first: TypedOperand[T] | None,
    *rest: TypedOperand[T],
) -> Expr[T]: ...
```

Used in: [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md)
<!-- /dorm:sig -->

Emits `greatest(arg1, arg2, ...)`.

### `least` {#least}

<!-- dorm:sig pgdorm:least -->
```python title="signature"
@overload
def least[T: PgValue](
    first: ValueExpr[T | None] | ValueExpr[T],
    *rest: TypedOperand[T],
) -> Expr[T]: ...

@overload
def least[T: PgValue](first: None, *rest: TypedOperand[T]) -> Expr[T]: ...

@overload
def least[T: PgValue](
    first: TypedOperand[T] | None,
    *rest: TypedOperand[T],
) -> Expr[T]: ...
```

Used in: [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md)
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
    filter: BoolPredicate | None = None,
) -> Expr[int]: ...
```

Used in: [Ch. 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md) · [Ch. 13 — The Nightly Feed](../story/13_staging_and_merge_import.md) · [Ch. 15 — A Million Door Scans](../story/15_partitioning_door_events.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · +6 more
<!-- /dorm:sig -->

Emits `count(*)` (when `col is None`) or `count([DISTINCT] <col>) [FILTER (WHERE <filter>)]`.

### `sum` {#sum}

<!-- dorm:sig pgdorm:sum -->
```python title="signature"
@overload
def sum(
    col: Col[Decimal] | Expr[Decimal] | Col[Decimal | None] | Expr[Decimal | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[Decimal | None]: ...

@overload
def sum(
    col: Col[int] | Expr[int] | Col[int | None] | Expr[int | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[int | Decimal | None]: ...

@overload
def sum(
    col: Col[float] | Expr[float] | Col[float | None] | Expr[float | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[float | None]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Cookbook · Disputed Folio Archival](../cookbook/disputed_folio_archival.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits `sum([DISTINCT] <col>)`.

### `avg` {#avg}

<!-- dorm:sig pgdorm:avg -->
```python title="signature"
def avg(
    col: ColBase | ExprBase,
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[Decimal | None]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `avg([DISTINCT] <col>)`.

### `min` {#min}

<!-- dorm:sig pgdorm:min -->
```python title="signature"
def min[T: PgValue](col: ValueExpr[T], *, filter: BoolPredicate | None = None) -> Expr[T | None]: ...
```

Used in: [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `min(<col>)`.

### `max` {#max}

<!-- dorm:sig pgdorm:max -->
```python title="signature"
def max[T: PgValue](col: ValueExpr[T], *, filter: BoolPredicate | None = None) -> Expr[T | None]: ...
```

Used in: [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `max(<col>)`.

### `array_agg` {#array_agg}

<!-- dorm:sig pgdorm:array_agg -->
```python title="signature"
def array_agg[T: PgValue](
    expr: ValueExpr[T],
    *,
    distinct: bool = False,
    order_by: OrderByArg = (),
    filter: BoolPredicate | None = None,
) -> Expr[list[T] | None]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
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
    order_by: OrderByArg = (),
    filter: BoolPredicate | None = None,
) -> Expr[str | None]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `string_agg([DISTINCT] <expr>, <sep> [ORDER BY ...]) [FILTER (WHERE ...)]`.

### `jsonb_agg` {#jsonb_agg}

<!-- dorm:sig pgdorm:jsonb_agg -->
```python title="signature"
def jsonb_agg(
    expr: ExprArg,
    *,
    distinct: bool = False,
    order_by: OrderByArg = (),
    filter: BoolPredicate | None = None,
) -> Expr[JsonValue | None]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `jsonb_agg([DISTINCT] <expr> [ORDER BY ...]) [FILTER (WHERE ...)]`.

### `bool_and` {#bool_and}

<!-- dorm:sig pgdorm:bool_and -->
```python title="signature"
def bool_and(
    expr: ValueExpr[bool] | ValueExpr[bool | None], *, filter: BoolPredicate | None = None
) -> Expr[bool | None]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `bool_and(<expr>) [FILTER (WHERE ...)]`.

### `bool_or` {#bool_or}

<!-- dorm:sig pgdorm:bool_or -->
```python title="signature"
def bool_or(
    expr: ValueExpr[bool] | ValueExpr[bool | None], *, filter: BoolPredicate | None = None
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
    order_by: OrderByArg,
) -> Expr[float | None]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits the ordered-set aggregate `percentile_cont(<fraction>) WITHIN GROUP (ORDER BY ...)`.

### `percentile_disc` {#percentile_disc}

<!-- dorm:sig pgdorm:percentile_disc -->
```python title="signature"
def percentile_disc[T: PgValue](
    fraction: float | ValueExpr[float],
    *,
    order_by: OrderByArg,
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

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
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

### `percent_rank` {#percent_rank}

<!-- dorm:sig pgdorm:percent_rank -->
```python title="signature"
def percent_rank() -> Expr[float]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md)
<!-- /dorm:sig -->

Emits `percent_rank()` (relative rank in `[0.0, 1.0]`). Chain with `.over(...)`.

### `cume_dist` {#cume_dist}

<!-- dorm:sig pgdorm:cume_dist -->
```python title="signature"
def cume_dist() -> Expr[float]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md)
<!-- /dorm:sig -->

Emits `cume_dist()` (cumulative distribution in `(0.0, 1.0]`). Chain with `.over(...)`.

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
type FrameBound = FrameBoundKind | tuple[int | timedelta | Decimal | float, FrameOffsetDir]
```
<!-- /dorm:sig -->

Start or end boundary of a `WindowFrame`.

### `rows_between` {#rows_between}

<!-- dorm:sig pgdorm:rows_between -->
```python title="signature"
def rows_between(start: _IntFrameBound, end: _IntFrameBound | None = None) -> WindowFrame: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Constructs a `ROWS BETWEEN <start> AND <end>` window frame.

### `range_between` {#range_between}

<!-- dorm:sig pgdorm:range_between -->
```python title="signature"
def range_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Constructs a `RANGE BETWEEN <start> AND <end>` window frame, supporting `FrameBoundKind` anchors as well as `(int | timedelta | Decimal | float, FrameOffsetDir)` offset bounds (e.g. `RANGE BETWEEN $1 PRECEDING AND CURRENT ROW` for rolling time windows).

### `groups_between` {#groups_between}

<!-- dorm:sig pgdorm:groups_between -->
```python title="signature"
def groups_between(start: _IntFrameBound, end: _IntFrameBound | None = None) -> WindowFrame: ...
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

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md) · [Wire Hydration & JSON Modes](../story/field_notes_wire_and_json.md)
<!-- /dorm:sig -->

Emits `to_tsvector([<config>, ]<document>)`.

### `to_tsquery` {#to_tsquery}

<!-- dorm:sig pgdorm:to_tsquery -->
```python title="signature"
def to_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `to_tsquery([<config>, ]<query>)`.

### `plainto_tsquery` {#plainto_tsquery}

<!-- dorm:sig pgdorm:plainto_tsquery -->
```python title="signature"
def plainto_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md) · [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `plainto_tsquery([<config>, ]<query>)`.

### `ts_headline` {#ts_headline}

<!-- dorm:sig pgdorm:ts_headline -->
```python title="signature"
def ts_headline(
    doc: ExprArg,
    query: ExprArg,
    *,
    config: str | RegConfig | None = None,
    options: str | None = None,
) -> Expr[str]: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Emits PostgreSQL `ts_headline([<config>::regconfig, ]<document>, <query>[, <options>])` to highlight full-text search matches. See [Extensions, Typed JSONB & Temporal Constraints](../guide/extensions-and-jsonb.md).

### `phraseto_tsquery` {#phraseto_tsquery}

<!-- dorm:sig pgdorm:phraseto_tsquery -->
```python title="signature"
def phraseto_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `phraseto_tsquery([<config>, ]<query>)`.

### `websearch_to_tsquery` {#websearch_to_tsquery}

<!-- dorm:sig pgdorm:websearch_to_tsquery -->
```python title="signature"
def websearch_to_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md) · [Wire Hydration & JSON Modes](../story/field_notes_wire_and_json.md)
<!-- /dorm:sig -->

Emits `websearch_to_tsquery([<config>, ]<query>)`.

### `ts_rank` {#ts_rank}

<!-- dorm:sig pgdorm:ts_rank -->
```python title="signature"
def ts_rank(vector: ExprArg, query: ExprArg) -> Expr[float]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md) · [Wire Hydration & JSON Modes](../story/field_notes_wire_and_json.md)
<!-- /dorm:sig -->

Emits `ts_rank(<vector>, <query>)`.

### `ts_rank_cd` {#ts_rank_cd}

<!-- dorm:sig pgdorm:ts_rank_cd -->
```python title="signature"
def ts_rank_cd(vector: ExprArg, query: ExprArg) -> Expr[float]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `ts_rank_cd(<vector>, <query>)` (cover-density ranking).

### `setweight` {#setweight}

<!-- dorm:sig pgdorm:setweight -->
```python title="signature"
def setweight(
    vector: ExprArg,
    weight: LexemeWeight | Literal["A", "B", "C", "D"],
) -> Expr[str]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits PostgreSQL `setweight(<vector>, <weight>)` assigning a typed `LexemeWeight` (`A`, `B`, `C`, or `D`) to a `tsvector` expression.

### `tsvector_concat` {#tsvector_concat}

<!-- dorm:sig pgdorm:tsvector_concat -->
```python title="signature"
def tsvector_concat(first: ExprArg, second: ExprArg, *rest: ExprArg) -> Expr[str]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Concatenates two or more `tsvector` expressions with PostgreSQL's `||` operator (combining weighted document sections cleanly for full-text ranking).

### `LexemeWeight` {#LexemeWeight}

<!-- dorm:sig pgdorm.typing:LexemeWeight -->
```python title="signature"
class LexemeWeight(StrEnum):
    A = "A"
    B = "B"
    C = "C"
    D = "D"
```
<!-- /dorm:sig -->

Strict `StrEnum` of PostgreSQL full-text lexeme weights (`A`, `B`, `C`, `D`) accepted by `pgd.setweight(...)`.

---

## JSONB & SQL/JSON Helpers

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

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `to_jsonb(<target>)`.

### `json_object` {#json_object}

<!-- dorm:sig pgdorm:json_object -->
```python title="signature"
def json_object(**fields: ExprArg) -> Expr[JsonObject]: ...
```
<!-- /dorm:sig -->

Emits SQL/JSON `json_build_object(k1, v1, ...)` from keyword pairs.

---

## Session Identity & System Columns

### `current_user` {#current_user}

<!-- dorm:sig pgdorm:current_user -->
```python title="signature"
def current_user() -> Expr[str]: ...
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Emits PostgreSQL's parentheseless `CURRENT_USER` expression (active privilege role inside the current transaction). See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `session_user` {#session_user}

<!-- dorm:sig pgdorm:session_user -->
```python title="signature"
def session_user() -> Expr[str]: ...
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Emits PostgreSQL's parentheseless `SESSION_USER` expression (original connection login role). See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `current_role` {#current_role}

<!-- dorm:sig pgdorm:current_role -->
```python title="signature"
def current_role() -> Expr[str]: ...
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Emits PostgreSQL's parentheseless `CURRENT_ROLE` expression (synonym for `CURRENT_USER`). See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `current_schema` {#current_schema}

<!-- dorm:sig pgdorm:current_schema -->
```python title="signature"
def current_schema() -> Expr[str | None]: ...
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Emits PostgreSQL's parentheseless `CURRENT_SCHEMA` expression (first existing schema on `search_path`, or `NULL`). See [Locks, PgBouncer & Recovery](../migrations/05_locks_pgbouncer_recovery.md).

### `current_catalog` {#current_catalog}

<!-- dorm:sig pgdorm:current_catalog -->
```python title="signature"
def current_catalog() -> Expr[str]: ...
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Emits PostgreSQL's parentheseless `CURRENT_CATALOG` expression (current database name). See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `xmax` {#xmax}

<!-- dorm:sig pgdorm:xmax -->
```python title="signature"
def xmax(table: TableRef) -> Col[int]: ...
```

Used in: [Ch. 8 — The 3 AM Task Board](../story/08_transactions_locks_queue.md)
<!-- /dorm:sig -->

Typed `Col[int]` referencing PostgreSQL's hidden `xmax` MVCC system column (`0` on newly inserted rows; non-zero when updated or row-locked). See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md).

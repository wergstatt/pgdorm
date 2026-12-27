# Expressions & Functions

Typed SQL expression builders, aggregates, grouping sets, window functions, PostgreSQL full-text search, and JSONB / SQL-JSON helpers.

See [Analytics Revenue Report](../story/11_analytics_revenue_report.md), [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md), and [Column Types & DDL](../story/04_column_types_and_ddl.md).

---

## Core Expressions & Operators

### `Expr` {#Expr}

<!-- dorm:sig pgdorm:Expr -->
```python title="signature"
class Expr[T](ExprBase, ValueExpr[T]):
    def is_null(self) -> Expr[bool]: ...
    def is_not_null(self) -> Expr[bool]: ...
    def is_true(self) -> Expr[bool]: ...
    def is_not_true(self) -> Expr[bool]: ...
    def is_false(self) -> Expr[bool]: ...
    def is_not_false(self) -> Expr[bool]: ...
    @overload
    def is_distinct_from[V](self: Expr[V | None], other: _C[V] | None) -> Expr[bool]: ...
    @overload
    def is_distinct_from(self, other: _C[T] | None) -> Expr[bool]: ...
    @overload
    def is_not_distinct_from[V](self: Expr[V | None], other: _C[V] | None) -> Expr[bool]: ...
    @overload
    def is_not_distinct_from(self, other: _C[T] | None) -> Expr[bool]: ...
    @overload
    def between[V](self: Expr[V | None], low: _C[V], high: _C[V]) -> Expr[bool]: ...
    @overload
    def between(self, low: _C[T], high: _C[T]) -> Expr[bool]: ...
    @overload
    def not_between[V](self: Expr[V | None], low: _C[V], high: _C[V]) -> Expr[bool]: ...
    @overload
    def not_between(self, low: _C[T], high: _C[T]) -> Expr[bool]: ...
    def in_any(self, values: _IS[T]) -> Expr[bool]: ...
    def ne_all(self, values: _IS[T]) -> Expr[bool]: ...
    def like[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]: ...
    def not_like[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]: ...
    def ilike[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]: ...
    def not_ilike[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]: ...
    def regex[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]: ...
    def not_regex[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]: ...
    def iregex[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]: ...
    def not_iregex[S: str](self: _EOpt[S], pattern: _StrArg) -> Expr[bool]: ...
    def startswith(self: _EOpt[str], prefix: str, *, case_sensitive: bool = True) -> Expr[bool]: ...
    def endswith(self: _EOpt[str], suffix: str, *, case_sensitive: bool = True) -> Expr[bool]: ...
    def like_template(self: _EOpt[str], template: Template) -> Expr[bool]: ...
    def ilike_template(self: _EOpt[str], template: Template) -> Expr[bool]: ...
    def concat(self, other: _StrArg) -> Expr[str]: ...
    def collate(self, collation: str) -> Expr[T]: ...
    def at_time_zone(self, tz: _StrArg) -> Expr[datetime]: ...
    @overload
    def contains(self: _EOpt[str], other: str, *, case_sensitive: bool = True) -> Expr[bool]: ...
    @overload
    def contains(self, other: object) -> Expr[bool]: ...
    def contained_by(self, other: object) -> Expr[bool]: ...
    @overload
    def overlaps[V](self: Expr[V | None], other: _C[V]) -> Expr[bool]: ...
    @overload
    def overlaps(self, other: _C[T]) -> Expr[bool]: ...
    def array_append[E](self: _EOpt[_L[E]], elem: _TOp[E]) -> Expr[_L[E]]: ...
    def array_prepend[E](self: _EOpt[_L[E]], elem: _TOp[E]) -> Expr[_L[E]]: ...
    @overload
    def array_cat[E](self: Expr[_L[E]], other: _Op[_L[E]]) -> Expr[_L[E]]: ...
    @overload
    def array_cat[E](self: Expr[_LN[E]], other: _TOp[_L[E]]) -> Expr[_L[E]]: ...
    @overload
    def array_cat[E](self: Expr[_LN[E]], other: _V[_LN[E]]) -> Expr[_LN[E]]: ...
    @overload
    def array_remove[E](self: Expr[_L[E]], elem: _TOp[E]) -> Expr[_L[E]]: ...
    @overload
    def array_remove[E](self: Expr[_LN[E]], elem: _TOp[E]) -> Expr[_LN[E]]: ...
    @overload
    def array_replace[E](self: Expr[_L[E]], old: _TOp[E], new: _TOp[E]) -> Expr[_L[E]]: ...
    @overload
    def array_replace[E](self: Expr[_LN[E]], old: _TOp[E], new: _TOp[E]) -> Expr[_LN[E]]: ...
    def json_get(self, key: _JsonKey) -> Expr[_pm.JsonValue]: ...
    def json_text(self, key: _JsonKey) -> Expr[str | None]: ...
    def json_contains(self, value: _Op[T] | _JsonArg) -> Expr[bool]: ...
    def json_has_key(self, key: _StrArg) -> Expr[bool]: ...
    def json_has_any_key(self, keys: _StrSeq) -> Expr[bool]: ...
    def json_has_all_keys(self, keys: _StrSeq) -> Expr[bool]: ...
    def ts_match(self, query: _StrArg) -> Expr[bool]: ...
    def ltree_ancestor_of(self, other: _StrArg) -> Expr[bool]: ...
    def ltree_descendant_of(self, other: _StrArg) -> Expr[bool]: ...
    def ltree_match(self, pattern: _StrArg) -> Expr[bool]: ...
    def ltree_concat(self, other: _StrArg) -> Expr[str]: ...
    def inet_contained_by(self, other: _InetArg) -> Expr[bool]: ...
    def inet_contained_by_or_eq(self, other: _InetArg) -> Expr[bool]: ...
    def inet_contains(self, other: _InetArg) -> Expr[bool]: ...
    def inet_contains_or_eq(self, other: _InetArg) -> Expr[bool]: ...
    def op[R](self, operator: InfixOp[R], other: object) -> Expr[R]: ...
    @overload
    def cast[R](self, target: TypeForm[R], *, returns: None = None) -> Expr[R]: ...
    @overload
    def cast[R](self, target: str | CustomType, *, returns: TypeForm[R]) -> Expr[R]: ...
    def alias(self, name: str) -> AliasedExpr[T]: ...
    def filter(self, predicate: BoolPredicate) -> Expr[T]: ...
    def within_group(self, *order_by: _s.OrderSpec | ExprBase) -> Expr[T]: ...
    def over(
        self,
        *,
        partition_by: _eb._PBy = None,
        order_by: _eb._OBy = None,
        frame: _s.WindowFrame | None = None,
    ) -> Expr[T]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Typed SQL expression node backed by `ExprNode`. Supports Python comparison (`==`, `!=`, `<`, `<=`, `>`, `>=`), arithmetic (`+`, `-`, `*`, `/`), boolean (`&`, `|`, `~`), aliasing (`.alias(...)`), ordering, and `.over(...)` window clauses. `.in_any(...)` compiles to constant-shape `= ANY($1)`.

### `OrderSpec` {#OrderSpec}

<!-- dorm:sig pgdorm.typing:OrderSpec -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class OrderSpec:
    expr: object
    descending: bool = False
    nulls_first: bool | None = None
    nulls_last: bool | None = None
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
def concat_template(template: Template) -> Expr[str]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Compiles a PEP 750 template literal (`t"..."`) into a parameterized PostgreSQL string concatenation expression (`||`), binding interpolated Python values and SQL expressions safely without string interpolation. Pairs with `Col.like_template(t"...")` and `Col.ilike_template(t"...")`.

### `ParamRef` {#ParamRef}

<!-- dorm:sig pgdorm.typing:ParamRef -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ParamRef[T](ParamRefBase, ValueExpr[T]):
    pg_type: str
    py_type: object = None
    binder: SlotBinder | None = field(default=None, compare=False)
```
<!-- /dorm:sig -->

Named typed parameter placeholder returned by `param(...)` for use with `prepare(...)`.

### `param` {#param}

<!-- dorm:sig pgdorm:param -->
```python title="signature"
def param[T](
    name: str,
    py_type: TypeForm[T],
    *,
    pg_type: str | None = None,
) -> ParamRef[T]: ...
```

Used in: [Prepared Queries](../guide/prepared-queries.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Declares a named bind parameter placeholder for `prepare(...)`.

### `lit` {#lit}

<!-- dorm:sig pgdorm:lit -->
```python title="signature"
def lit[T](value: T, pg_type: str | CustomType | TypeForm[object] | None = None) -> Expr[T]: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · +6 more
<!-- /dorm:sig -->

Wraps a Python value as a bound SQL expression parameter.

### `func` {#func}

<!-- dorm:sig pgdorm:func -->
```python title="signature"
func = _FuncNamespace()
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · +6 more
<!-- /dorm:sig -->

Helper for calling arbitrary PostgreSQL SQL functions (e.g., `pgd.func("lower", Guest.email)`, `pgd.func("date_trunc", "day", Booking.created_at)`).

### `cast` {#cast}

<!-- dorm:sig pgdorm:cast -->
```python title="signature"
@overload
def cast[R](value: object, target: TypeForm[R], *, returns: None = None) -> Expr[R]: ...

@overload
def cast[R](value: object, target: str | CustomType, *, returns: TypeForm[R]) -> Expr[R]: ...
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits `cast(<expr> AS <pg_type>)`. Pass a direct Python type (e.g., `pgd.cast(expr, int)`), or a SQL type name string / `CustomType` (e.g., `"INTEGER"`, `"NUMERIC(10, 2)"`) with a required `returns=` Python type.

### `case` {#case}

<!-- dorm:sig pgdorm:case -->
```python title="signature"
@overload
def case[T](
    *whens: tuple[BoolPredicate, ValueExpr[T]],
    else_: ValueExpr[T],
    pg_type: str | None = None,
) -> Expr[T]: ...

@overload
def case[T](
    *whens: tuple[BoolPredicate, ValueExpr[T]],
    else_: T,
    pg_type: str | None = None,
) -> Expr[T]: ...

@overload
def case[T](
    *whens: tuple[BoolPredicate, T | ValueExpr[T]],
    else_: T | ValueExpr[T],
    pg_type: str | TypeForm[T] | None = None,
) -> Expr[T]: ...

@overload
def case[T](
    *whens: tuple[BoolPredicate, ValueExpr[T] | None],
    else_: ValueExpr[T] | T | None = ...,
    pg_type: str | TypeForm[T] | None = None,
) -> Expr[T | None]: ...

@overload
def case[T](
    *whens: tuple[BoolPredicate, T | ValueExpr[T] | None],
    else_: T | ValueExpr[T] | None,
    pg_type: str | TypeForm[T] | None = None,
) -> Expr[T | None]: ...

@overload
def case[T](
    *whens: tuple[BoolPredicate, T | ValueExpr[T] | None],
    pg_type: str | TypeForm[T] | None = None,
) -> Expr[T | None]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Emits a SQL `CASE WHEN ... THEN ... ELSE ... END` expression.

### `extract` {#extract}

<!-- dorm:sig pgdorm:extract -->
```python title="signature"
def extract(
    field: ExtractField,
    expr: ExprBase | date | datetime | time | timedelta | Interval,
) -> Expr[Decimal]: ...
```
<!-- /dorm:sig -->

Emits `extract(<field> FROM <source>)`.

### `now` {#now}

<!-- dorm:sig pgdorm:now -->
```python title="signature"
def now() -> _NowExpr: ...
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Emits PostgreSQL `now()` returning `TIMESTAMPTZ`.

### `tuple_` {#tuple_}

<!-- dorm:sig pgdorm:tuple_ -->
```python title="signature"
@overload
def tuple_[T1](a: _TArg[T1]) -> Expr[tuple[T1]]: ...

@overload
def tuple_[T1, T2](a: _TArg[T1], b: _TArg[T2]) -> Expr[tuple[T1, T2]]: ...

@overload
def tuple_[T1, T2, T3](a: _TArg[T1], b: _TArg[T2], c: _TArg[T3]) -> Expr[tuple[T1, T2, T3]]: ...

@overload
def tuple_[T1, T2, T3, T4](
    a: _TArg[T1], b: _TArg[T2], c: _TArg[T3], d: _TArg[T4]
) -> Expr[tuple[T1, T2, T3, T4]]: ...

@overload
def tuple_(*items: object) -> Expr[tuple[object, ...]]: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Builds a SQL row-value tuple `(a, b, ...)` for keyset pagination comparisons (`tuple_(Booking.created_at, Booking.booking_id) > (last_ts, last_id)`). See [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

### `and_` {#and_}

<!-- dorm:sig pgdorm:and_ -->
```python title="signature"
@overload
def and_(first: BoolPredicate, /, *rest: BoolPredicate | None) -> Expr[bool]: ...

@overload
def and_(
    first: BoolPredicate | None, second: BoolPredicate, /, *rest: BoolPredicate | None
) -> Expr[bool]: ...

@overload
def and_(*preds: BoolPredicate | None) -> Expr[bool] | None: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Combines boolean expressions with SQL `AND`.

### `or_` {#or_}

<!-- dorm:sig pgdorm:or_ -->
```python title="signature"
@overload
def or_(first: BoolPredicate, /, *rest: BoolPredicate | None) -> Expr[bool]: ...

@overload
def or_(
    first: BoolPredicate | None, second: BoolPredicate, /, *rest: BoolPredicate | None
) -> Expr[bool]: ...

@overload
def or_(*preds: BoolPredicate | None) -> Expr[bool] | None: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Combines boolean expressions with SQL `OR`.

### `coalesce` {#coalesce}

<!-- dorm:sig pgdorm:coalesce -->
```python title="signature"
@overload
def coalesce[T](
    first: None, second: ValueExpr[T], *rest: ValueExpr[T | None] | T | None
) -> Expr[T]: ...

@overload
def coalesce[T](first: None, second: T, *rest: T | ValueExpr[T | None] | None) -> Expr[T]: ...

@overload
def coalesce[T](
    first: ValueExpr[T | None] | None, second: ValueExpr[T], *rest: ValueExpr[T | None] | T | None
) -> Expr[T]: ...

@overload
def coalesce[T](
    first: T | ValueExpr[T | None] | None,
    second: T | ValueExpr[T],
    *rest: T | ValueExpr[T | None] | None,
) -> Expr[T]: ...

@overload
def coalesce[T](first: ValueExpr[T], *rest: ValueExpr[T | None] | T | None) -> Expr[T]: ...

@overload
def coalesce[T](first: T, *rest: T | ValueExpr[T | None] | None) -> Expr[T]: ...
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
def nullif[T](a: ValueExpr[T], b: ValueExpr[T | None] | T | None) -> Expr[T | None]: ...

@overload
def nullif[T](a: None, b: ValueExpr[T]) -> Expr[T | None]: ...

@overload
def nullif[T](a: None, b: T) -> Expr[T | None]: ...

@overload
def nullif[T](
    a: T | ValueExpr[T | None] | None, b: T | ValueExpr[T | None] | None
) -> Expr[T | None]: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Emits `nullif(a, b)`.

### `greatest` {#greatest}

<!-- dorm:sig pgdorm:greatest -->
```python title="signature"
@overload
def greatest[T](first: ValueExpr[T], *rest: ValueExpr[T] | T) -> Expr[T]: ...

@overload
def greatest[T](
    first: None, second: ValueExpr[T], *rest: ValueExpr[T | None] | T | None
) -> Expr[T]: ...

@overload
def greatest[T](first: None, second: T, *rest: T | ValueExpr[T | None] | None) -> Expr[T]: ...

@overload
def greatest[T](
    first: ValueExpr[T | None] | None, second: ValueExpr[T], *rest: ValueExpr[T | None] | T | None
) -> Expr[T]: ...

@overload
def greatest[T](
    first: T | ValueExpr[T | None] | None,
    second: T | ValueExpr[T],
    *rest: T | ValueExpr[T | None] | None,
) -> Expr[T]: ...

@overload
def greatest[T](first: T, *rest: T | ValueExpr[T]) -> Expr[T]: ...
```

Used in: [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md)
<!-- /dorm:sig -->

Emits `greatest(arg1, arg2, ...)`.

### `least` {#least}

<!-- dorm:sig pgdorm:least -->
```python title="signature"
@overload
def least[T](first: ValueExpr[T], *rest: ValueExpr[T] | T) -> Expr[T]: ...

@overload
def least[T](
    first: None, second: ValueExpr[T], *rest: ValueExpr[T | None] | T | None
) -> Expr[T]: ...

@overload
def least[T](first: None, second: T, *rest: T | ValueExpr[T | None] | None) -> Expr[T]: ...

@overload
def least[T](
    first: ValueExpr[T | None] | None, second: ValueExpr[T], *rest: ValueExpr[T | None] | T | None
) -> Expr[T]: ...

@overload
def least[T](
    first: T | ValueExpr[T | None] | None,
    second: T | ValueExpr[T],
    *rest: T | ValueExpr[T | None] | None,
) -> Expr[T]: ...

@overload
def least[T](first: T, *rest: T | ValueExpr[T]) -> Expr[T]: ...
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
    expr: ExprBase | None = None,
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
    expr: Expr[Decimal] | Expr[Decimal | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[Decimal | None]: ...

@overload
def sum(
    expr: Expr[float] | Expr[float | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[float | None]: ...

@overload
def sum(
    expr: Expr[int] | Expr[int | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[int | Decimal | None]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Cookbook · Disputed Folio Archival](../cookbook/disputed_folio_archival.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits `sum([DISTINCT] <col>)`.

### `avg` {#avg}

<!-- dorm:sig pgdorm:avg -->
```python title="signature"
@overload
def avg(
    expr: Expr[Decimal] | Expr[Decimal | None] | Expr[int] | Expr[int | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[Decimal | None]: ...

@overload
def avg(
    expr: Expr[float] | Expr[float | None],
    *,
    distinct: bool = False,
    filter: BoolPredicate | None = None,
) -> Expr[float | None]: ...

@overload
def avg(
    expr: ExprBase, *, distinct: bool = False, filter: BoolPredicate | None = None
) -> Expr[Decimal | float | None]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `avg([DISTINCT] <col>)`.

### `min` {#min}

<!-- dorm:sig pgdorm:min -->
```python title="signature"
def min[T](
    expr: Expr[T],
    *,
    filter: BoolPredicate | None = None,
) -> Expr[T | None]: ...
```

Used in: [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `min(<col>)`.

### `max` {#max}

<!-- dorm:sig pgdorm:max -->
```python title="signature"
def max[T](
    expr: Expr[T],
    *,
    filter: BoolPredicate | None = None,
) -> Expr[T | None]: ...
```

Used in: [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `max(<col>)`.

### `array_agg` {#array_agg}

<!-- dorm:sig pgdorm:array_agg -->
```python title="signature"
def array_agg[T](
    expr: Expr[T],
    *,
    distinct: bool = False,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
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
    expr: Expr[str] | Expr[str | None],
    delimiter: str | Expr[str] | ParamRef[str] | UntypedParamRef,
    *,
    distinct: bool = False,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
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
    expr: ExprBase,
    *,
    distinct: bool = False,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    filter: BoolPredicate | None = None,
) -> Expr[list[object] | None]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `jsonb_agg([DISTINCT] <expr> [ORDER BY ...]) [FILTER (WHERE ...)]`.

### `bool_and` {#bool_and}

<!-- dorm:sig pgdorm:bool_and -->
```python title="signature"
def bool_and(
    expr: BoolPredicate,
    *,
    filter: BoolPredicate | None = None,
) -> Expr[bool | None]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `bool_and(<expr>) [FILTER (WHERE ...)]`.

### `bool_or` {#bool_or}

<!-- dorm:sig pgdorm:bool_or -->
```python title="signature"
def bool_or(
    expr: BoolPredicate,
    *,
    filter: BoolPredicate | None = None,
) -> Expr[bool | None]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `bool_or(<expr>) [FILTER (WHERE ...)]`.

### `percentile_cont` {#percentile_cont}

<!-- dorm:sig pgdorm:percentile_cont -->
```python title="signature"
def percentile_cont(
    fraction: float | Decimal | Expr[float] | ParamRef[float],
    *,
    within_group: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    order_by: OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None = None,
    filter: BoolPredicate | None = None,
) -> Expr[float | None]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits the ordered-set aggregate `percentile_cont(<fraction>) WITHIN GROUP (ORDER BY ...)`.

### `percentile_disc` {#percentile_disc}

<!-- dorm:sig pgdorm:percentile_disc -->
```python title="signature"
def percentile_disc[T](
    fraction: float | Decimal | Expr[float] | ParamRef[float],
    *,
    within_group: OrderSpec | Expr[T] | Sequence[OrderSpec | Expr[T]] | None = None,
    order_by: OrderSpec | Expr[T] | Sequence[OrderSpec | Expr[T]] | None = None,
    filter: BoolPredicate | None = None,
) -> Expr[T | None]: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits the ordered-set aggregate `percentile_disc(<fraction>) WITHIN GROUP (ORDER BY ...)`.

### `rollup` {#rollup}

<!-- dorm:sig pgdorm:rollup -->
```python title="signature"
def rollup(*cols: ExprBase) -> GroupByItem: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md)
<!-- /dorm:sig -->

Produces a `ROLLUP(...)` grouping specification for `Select.group_by(...)`. See [Analytics Revenue Report](../story/11_analytics_revenue_report.md).

### `cube` {#cube}

<!-- dorm:sig pgdorm:cube -->
```python title="signature"
def cube(*cols: ExprBase) -> GroupByItem: ...
```
<!-- /dorm:sig -->

Produces a `CUBE(...)` grouping specification for `Select.group_by(...)`.

### `grouping_sets` {#grouping_sets}

<!-- dorm:sig pgdorm:grouping_sets -->
```python title="signature"
def grouping_sets(*sets: Sequence[ExprBase] | ExprBase) -> GroupByItem: ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Produces a `GROUPING SETS ((...), ...)` specification for `Select.group_by(...)`.

### `grouping` {#grouping}

<!-- dorm:sig pgdorm:grouping -->
```python title="signature"
def grouping(*cols: ExprBase) -> Expr[int]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md)
<!-- /dorm:sig -->

Emits PostgreSQL `grouping(...)` bitmask expression for distinguishing subtotal rows.

### `GroupBySpec` {#GroupBySpec}

<!-- dorm:sig pgdorm.typing:GroupBySpec -->
```python title="signature"
type GroupBySpec = GroupByItem | ExprBase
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
def lag[T](
    expr: Expr[T],
    offset: int | Expr[int] | ParamRef[int] | None = None,
    default: T | Expr[T] | ParamRef[T] | None = None,
) -> Expr[T | None]: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits `lag(<expr>, <offset>, <default>)`. Chain with `.over(...)`.

### `lead` {#lead}

<!-- dorm:sig pgdorm:lead -->
```python title="signature"
def lead[T](
    expr: Expr[T],
    offset: int | Expr[int] | ParamRef[int] | None = None,
    default: T | Expr[T] | ParamRef[T] | None = None,
) -> Expr[T | None]: ...
```

Used in: [Cookbook · Occupancy Gaps & Percentiles](../cookbook/occupancy_gaps_and_windows.md)
<!-- /dorm:sig -->

Emits `lead(<expr>, <offset>, <default>)`. Chain with `.over(...)`.

### `first_value` {#first_value}

<!-- dorm:sig pgdorm:first_value -->
```python title="signature"
def first_value[T](expr: Expr[T]) -> Expr[T | None]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `first_value(<expr>)`. Chain with `.over(...)`.

### `last_value` {#last_value}

<!-- dorm:sig pgdorm:last_value -->
```python title="signature"
def last_value[T](expr: Expr[T]) -> Expr[T | None]: ...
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
    start: FrameBoundKind | tuple[int | timedelta | Decimal | float, FrameOffsetDir] = (
        FrameBoundKind.UNBOUNDED_PRECEDING
    )
    end: FrameBoundKind | tuple[int | timedelta | Decimal | float, FrameOffsetDir] | None = None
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
type FrameBound = FrameBoundKind | tuple[int | float | Decimal | timedelta, FrameOffsetDir]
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
def to_tsvector(
    first: _FtsText,
    second: _FtsText | None = None,
    *,
    config: _FtsConfig | None = None,
) -> Expr[str]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md) · [Wire Hydration & JSON Modes](../story/field_notes_wire_and_json.md)
<!-- /dorm:sig -->

Emits `to_tsvector([<config>, ]<document>)`.

### `to_tsquery` {#to_tsquery}

<!-- dorm:sig pgdorm:to_tsquery -->
```python title="signature"
def to_tsquery(
    first: _FtsText, second: _FtsText | None = None, *, config: _FtsConfig | None = None
) -> Expr[str]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `to_tsquery([<config>, ]<query>)`.

### `plainto_tsquery` {#plainto_tsquery}

<!-- dorm:sig pgdorm:plainto_tsquery -->
```python title="signature"
def plainto_tsquery(
    first: _FtsText, second: _FtsText | None = None, *, config: _FtsConfig | None = None
) -> Expr[str]: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md) · [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `plainto_tsquery([<config>, ]<query>)`.

### `ts_headline` {#ts_headline}

<!-- dorm:sig pgdorm:ts_headline -->
```python title="signature"
def ts_headline(
    document: Expr[str] | Expr[str | None],
    query: ExprBase,
    *,
    config: str | ExprBase | None = None,
    options: str | Expr[str] | None = None,
) -> Expr[str]: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Emits PostgreSQL `ts_headline([<config>::regconfig, ]<document>, <query>[, <options>])` to highlight full-text search matches. See [Extensions, Typed JSONB & Temporal Constraints](../guide/extensions-and-jsonb.md).

### `phraseto_tsquery` {#phraseto_tsquery}

<!-- dorm:sig pgdorm:phraseto_tsquery -->
```python title="signature"
def phraseto_tsquery(
    first: _FtsText, second: _FtsText | None = None, *, config: _FtsConfig | None = None
) -> Expr[str]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `phraseto_tsquery([<config>, ]<query>)`.

### `websearch_to_tsquery` {#websearch_to_tsquery}

<!-- dorm:sig pgdorm:websearch_to_tsquery -->
```python title="signature"
def websearch_to_tsquery(
    first: _FtsText, second: _FtsText | None = None, *, config: _FtsConfig | None = None
) -> Expr[str]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md) · [Wire Hydration & JSON Modes](../story/field_notes_wire_and_json.md)
<!-- /dorm:sig -->

Emits `websearch_to_tsquery([<config>, ]<query>)`.

### `ts_rank` {#ts_rank}

<!-- dorm:sig pgdorm:ts_rank -->
```python title="signature"
def ts_rank(vector: _FtsText, query: _FtsText) -> Expr[float]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md) · [Wire Hydration & JSON Modes](../story/field_notes_wire_and_json.md)
<!-- /dorm:sig -->

Emits `ts_rank(<vector>, <query>)`.

### `ts_rank_cd` {#ts_rank_cd}

<!-- dorm:sig pgdorm:ts_rank_cd -->
```python title="signature"
def ts_rank_cd(vector: _FtsText, query: _FtsText) -> Expr[float]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `ts_rank_cd(<vector>, <query>)` (cover-density ranking).

### `setweight` {#setweight}

<!-- dorm:sig pgdorm:setweight -->
```python title="signature"
def setweight(vector: _FtsText, weight: LexemeWeight | str) -> Expr[str]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits PostgreSQL `setweight(<vector>, <weight>)` assigning a typed `LexemeWeight` (`A`, `B`, `C`, or `D`) to a `tsvector` expression.

### `tsvector_concat` {#tsvector_concat}

<!-- dorm:sig pgdorm:tsvector_concat -->
```python title="signature"
def tsvector_concat(*vectors: _FtsText) -> Expr[str]: ...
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
def table_row(target: object) -> Expr[object]: ...
```
<!-- /dorm:sig -->

References a whole-row composite value (`<table>`) for use with `row_to_json(...)` or `to_jsonb(...)`.

### `row_to_json` {#row_to_json}

<!-- dorm:sig pgdorm:row_to_json -->
```python title="signature"
def row_to_json(target: object) -> Expr[JsonObject]: ...
```
<!-- /dorm:sig -->

Emits `row_to_json(<target>)`.

### `to_jsonb` {#to_jsonb}

<!-- dorm:sig pgdorm:to_jsonb -->
```python title="signature"
def to_jsonb(target: object) -> Expr[JsonObject]: ...
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Emits `to_jsonb(<target>)`.

### `json_object` {#json_object}

<!-- dorm:sig pgdorm:json_object -->
```python title="signature"
def json_object(**fields: object) -> Expr[JsonObject]: ...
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
def xmax(table: object) -> Col[int]: ...
```

Used in: [Ch. 8 — The 3 AM Task Board](../story/08_transactions_locks_queue.md)
<!-- /dorm:sig -->

Typed `Col[int]` referencing PostgreSQL's hidden `xmax` MVCC system column (`0` on newly inserted rows; non-zero when updated or row-locked). See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md).

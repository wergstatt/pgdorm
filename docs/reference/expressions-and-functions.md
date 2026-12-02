# Expressions & Functions

Typed SQL expression builders, aggregates, grouping sets, window functions, PostgreSQL full-text search, and JSONB / SQL-JSON helpers.

See [Analytics Revenue Report](../story/11_analytics_revenue_report.md), [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md), and [Column Types & DDL](../story/04_column_types_and_ddl.md).

---

## Core Expressions & Operators

### `Expr` {#Expr}

```python title="signature"
class Expr[T]:
    def as_(self, alias: str) -> Expr[T]: ...
    def asc(self, *, nulls: Literal["first", "last"] | None = None) -> OrderSpec: ...
    def desc(self, *, nulls: Literal["first", "last"] | None = None) -> OrderSpec: ...
    def over(
        self,
        *,
        partition_by: Sequence[Col[Any] | Expr[Any]] = (),
        order_by: Sequence[OrderSpec | Col[Any] | Expr[Any]] = (),
        frame: WindowFrame | None = None,
    ) -> Expr[T]: ...
    def is_null(self) -> Expr[bool]: ...
    def is_not_null(self) -> Expr[bool]: ...
    def in_(self, values: Sequence[T]) -> Expr[bool]: ...
```

Typed SQL expression node backed by `RustExpr`. Supports Python comparison (`==`, `!=`, `<`, `<=`, `>`, `>=`), arithmetic (`+`, `-`, `*`, `/`), boolean (`&`, `|`, `~`), aliasing (`.as_(...)`), ordering, and `.over(...)` window clauses. `.in_(...)` compiles to constant-shape `= ANY($1)`.

### `OrderSpec` {#OrderSpec}

```python title="signature"
class OrderSpec: ...
```

Ordering specification produced by `.asc(...)` or `.desc(...)` on a `Col` or `Expr`, passed to `Select.order_by(...)`, `Index(...)`, or window/aggregate `order_by=`.

### `ParamRef` {#ParamRef}

```python title="signature"
class ParamRef[T]: ...
```

Named typed parameter placeholder returned by `param(...)` for use with `prepare(...)`.

### `param` {#param}

```python title="signature"
def param[T](name: str, pg_type: type[T] | str) -> ParamRef[T]: ...
```

Declares a named bind parameter placeholder for `prepare(...)`.

### `lit` {#lit}

```python title="signature"
def lit[T: PgValue](value: T, *, pg_type: str | None = None) -> Expr[T]: ...
```

Wraps a Python value as a bound SQL expression parameter.

### `col_ref` {#col_ref}

```python title="signature"
def col_ref(name: str, *, table: str | None = None, pg_type: str | None = None) -> Expr[PgValue]: ...
```

Constructs an explicit column reference expression (e.g., referencing a CTE or lateral alias column by name).

### `func` {#func}

```python title="signature"
class _FuncNamespace:
    def __getattr__(self, name: str) -> Callable[..., Expr[PgValue]]: ...

func: _FuncNamespace
```

Dynamic namespace for calling arbitrary PostgreSQL SQL functions (e.g., `func.lower(Guest.email)`, `func.date_trunc("day", Booking.created_at)`).

### `cast` {#cast}

```python title="signature"
def cast[T](expr: Expr[Any] | Col[Any] | PgValue, pg_type: str) -> Expr[T]: ...
```

Emits `CAST(<expr> AS <pg_type>)`.

### `case` {#case}

```python title="signature"
def case[T](
    *whens: tuple[Expr[bool], Expr[T] | Col[T] | T],
    else_: Expr[T] | Col[T] | T | None = None,
) -> Expr[T]: ...
```

Emits a SQL `CASE WHEN ... THEN ... ELSE ... END` expression.

### `extract` {#extract}

```python title="signature"
def extract(field: str, source: Expr[Any] | Col[Any]) -> Expr[Decimal]: ...
```

Emits `EXTRACT(<field> FROM <source>)`.

### `now` {#now}

```python title="signature"
def now() -> Expr[datetime]: ...
```

Emits PostgreSQL `now()` returning `TIMESTAMPTZ`.

### `tuple_` {#tuple_}

```python title="signature"
def tuple_(
    first: Col[Any] | Expr[Any],
    second: Col[Any] | Expr[Any],
    *rest: Col[Any] | Expr[Any],
) -> Expr[Any]: ...
```

Builds a SQL row-value tuple `(a, b, ...)` for keyset pagination comparisons (`tuple_(Booking.created_at, Booking.booking_id) > (last_ts, last_id)`). See [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

### `and_` {#and_}

```python title="signature"
def and_(*predicates: Expr[bool]) -> Expr[bool]: ...
```

Combines boolean expressions with SQL `AND`.

### `or_` {#or_}

```python title="signature"
def or_(*predicates: Expr[bool]) -> Expr[bool]: ...
```

Combines boolean expressions with SQL `OR`.

### `coalesce` {#coalesce}

```python title="signature"
def coalesce[T](*args: Expr[T | None] | Col[T | None] | T) -> Expr[T]: ...
```

Emits `COALESCE(arg1, arg2, ...)`.

### `nullif` {#nullif}

```python title="signature"
def nullif[T](a: Expr[T] | Col[T] | T, b: Expr[T] | Col[T] | T) -> Expr[T | None]: ...
```

Emits `NULLIF(a, b)`.

### `greatest` {#greatest}

```python title="signature"
def greatest[T](*args: Expr[T] | Col[T] | T) -> Expr[T]: ...
```

Emits `GREATEST(arg1, arg2, ...)`.

### `least` {#least}

```python title="signature"
def least[T](*args: Expr[T] | Col[T] | T) -> Expr[T]: ...
```

Emits `LEAST(arg1, arg2, ...)`.

---

## Aggregates & Grouping Sets

### `count` {#count}

```python title="signature"
def count(
    col: Col[Any] | Expr[Any] | None = None,
    *,
    distinct: bool = False,
    filter: Expr[bool] | None = None,
) -> Expr[int]: ...
```

Emits `count(*)` (when `col is None`) or `count([DISTINCT] <col>) [FILTER (WHERE <filter>)]`.

### `sum` {#sum}

```python title="signature"
def sum(col: Col[Any] | Expr[Any], *, distinct: bool = False) -> Expr[Any]: ...
```

Emits `sum([DISTINCT] <col>)`.

### `avg` {#avg}

```python title="signature"
def avg(col: Col[Any] | Expr[Any], *, distinct: bool = False) -> Expr[Decimal | None]: ...
```

Emits `avg([DISTINCT] <col>)`.

### `min` {#min}

```python title="signature"
def min[T](col: Col[T] | Expr[T]) -> Expr[T | None]: ...
```

Emits `min(<col>)`.

### `max` {#max}

```python title="signature"
def max[T](col: Col[T] | Expr[T]) -> Expr[T | None]: ...
```

Emits `max(<col>)`.

### `array_agg` {#array_agg}

```python title="signature"
def array_agg[T](
    expr: Col[T] | Expr[T],
    *,
    distinct: bool = False,
    order_by: Sequence[OrderSpec] = (),
    filter: Expr[bool] | None = None,
) -> Expr[list[T] | None]: ...
```

Emits `array_agg([DISTINCT] <expr> [ORDER BY ...]) [FILTER (WHERE ...)]`.

### `string_agg` {#string_agg}

```python title="signature"
def string_agg(
    expr: Col[str] | Expr[str],
    sep: str | Expr[str],
    *,
    distinct: bool = False,
    order_by: Sequence[OrderSpec] = (),
    filter: Expr[bool] | None = None,
) -> Expr[str | None]: ...
```

Emits `string_agg([DISTINCT] <expr>, <sep> [ORDER BY ...]) [FILTER (WHERE ...)]`.

### `jsonb_agg` {#jsonb_agg}

```python title="signature"
def jsonb_agg(
    expr: Col[Any] | Expr[Any],
    *,
    distinct: bool = False,
    order_by: Sequence[OrderSpec] = (),
    filter: Expr[bool] | None = None,
) -> Expr[JsonValue]: ...
```

Emits `jsonb_agg([DISTINCT] <expr> [ORDER BY ...]) [FILTER (WHERE ...)]`.

### `bool_and` {#bool_and}

```python title="signature"
def bool_and(expr: Col[bool] | Expr[bool], *, filter: Expr[bool] | None = None) -> Expr[bool | None]: ...
```

Emits `bool_and(<expr>) [FILTER (WHERE ...)]`.

### `bool_or` {#bool_or}

```python title="signature"
def bool_or(expr: Col[bool] | Expr[bool], *, filter: Expr[bool] | None = None) -> Expr[bool | None]: ...
```

Emits `bool_or(<expr>) [FILTER (WHERE ...)]`.

### `percentile_cont` {#percentile_cont}

```python title="signature"
def percentile_cont(
    fraction: float | Expr[float],
    *,
    order_by: OrderSpec | Col[Any] | Sequence[OrderSpec | Col[Any]],
) -> Expr[float | None]: ...
```

Emits the ordered-set aggregate `percentile_cont(<fraction>) WITHIN GROUP (ORDER BY ...)`.

### `percentile_disc` {#percentile_disc}

```python title="signature"
def percentile_disc[T](
    fraction: float | Expr[float],
    *,
    order_by: OrderSpec | Col[T] | Sequence[OrderSpec | Col[T]],
) -> Expr[T | None]: ...
```

Emits the ordered-set aggregate `percentile_disc(<fraction>) WITHIN GROUP (ORDER BY ...)`.

### `rollup` {#rollup}

```python title="signature"
def rollup(first: Col[Any] | Expr[Any], *rest: Col[Any] | Expr[Any]) -> GroupBySpec: ...
```

Produces a `ROLLUP(...)` grouping specification for `Select.group_by(...)`. See [Analytics Revenue Report](../story/11_analytics_revenue_report.md).

### `cube` {#cube}

```python title="signature"
def cube(first: Col[Any] | Expr[Any], *rest: Col[Any] | Expr[Any]) -> GroupBySpec: ...
```

Produces a `CUBE(...)` grouping specification for `Select.group_by(...)`.

### `grouping_sets` {#grouping_sets}

```python title="signature"
def grouping_sets(*sets: Sequence[Col[Any] | Expr[Any]]) -> GroupBySpec: ...
```

Produces a `GROUPING SETS ((...), ...)` specification for `Select.group_by(...)`.

### `grouping` {#grouping}

```python title="signature"
def grouping(first: Col[Any] | Expr[Any], *rest: Col[Any] | Expr[Any]) -> Expr[int]: ...
```

Emits PostgreSQL `GROUPING(...)` bitmask expression for distinguishing subtotal rows.

### `GroupBySpec` {#GroupBySpec}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class GroupBySpec:
    kind: Literal["rollup", "cube", "grouping_sets"]
```

Structured grouping-set specification returned by `rollup(...)`, `cube(...)`, and `grouping_sets(...)`.

---

## Window Functions & Frames

### `row_number` {#row_number}

```python title="signature"
def row_number() -> Expr[int]: ...
```

Emits `row_number()`. Chain with `.over(...)`.

### `rank` {#rank}

```python title="signature"
def rank() -> Expr[int]: ...
```

Emits `rank()`. Chain with `.over(...)`.

### `dense_rank` {#dense_rank}

```python title="signature"
def dense_rank() -> Expr[int]: ...
```

Emits `dense_rank()`. Chain with `.over(...)`.

### `lag` {#lag}

```python title="signature"
def lag[T](
    expr: Col[T] | Expr[T],
    offset: int = 1,
    default: T | Expr[T] | None = None,
) -> Expr[T | None]: ...
```

Emits `lag(<expr>, <offset>, <default>)`. Chain with `.over(...)`.

### `lead` {#lead}

```python title="signature"
def lead[T](
    expr: Col[T] | Expr[T],
    offset: int = 1,
    default: T | Expr[T] | None = None,
) -> Expr[T | None]: ...
```

Emits `lead(<expr>, <offset>, <default>)`. Chain with `.over(...)`.

### `first_value` {#first_value}

```python title="signature"
def first_value[T](expr: Col[T] | Expr[T]) -> Expr[T | None]: ...
```

Emits `first_value(<expr>)`. Chain with `.over(...)`.

### `last_value` {#last_value}

```python title="signature"
def last_value[T](expr: Col[T] | Expr[T]) -> Expr[T | None]: ...
```

Emits `last_value(<expr>)`. Chain with `.over(...)`.

### `WindowFrame` {#WindowFrame}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class WindowFrame:
    units: FrameUnits
    start: FrameBound
    end: FrameBound | None = None
```

Window frame clause passed to `Expr.over(frame=...)`.

### `FrameUnits` {#FrameUnits}

```python title="signature"
type FrameUnits = Literal["ROWS", "RANGE", "GROUPS"]
```

Window frame mode (`ROWS`, `RANGE`, or `GROUPS`).

### `FrameBound` {#FrameBound}

```python title="signature"
type FrameBound = Literal["UNBOUNDED PRECEDING", "CURRENT ROW", "UNBOUNDED FOLLOWING"] | tuple[int, Literal["PRECEDING", "FOLLOWING"]]
```

Start or end boundary of a `WindowFrame`.

### `rows_between` {#rows_between}

```python title="signature"
def rows_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame: ...
```

Constructs a `ROWS BETWEEN <start> AND <end>` window frame.

### `range_between` {#range_between}

```python title="signature"
def range_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame: ...
```

Constructs a `RANGE BETWEEN <start> AND <end>` window frame.

### `groups_between` {#groups_between}

```python title="signature"
def groups_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame: ...
```

Constructs a `GROUPS BETWEEN <start> AND <end>` window frame.

---

## Full-Text Search

### `to_tsvector` {#to_tsvector}

```python title="signature"
def to_tsvector(document: Expr[Any] | Col[Any] | str, *, config: str | None = None) -> Expr[str]: ...
```

Emits `to_tsvector([<config>, ]<document>)`.

### `to_tsquery` {#to_tsquery}

```python title="signature"
def to_tsquery(query: Expr[Any] | Col[Any] | str, *, config: str | None = None) -> Expr[str]: ...
```

Emits `to_tsquery([<config>, ]<query>)`.

### `plainto_tsquery` {#plainto_tsquery}

```python title="signature"
def plainto_tsquery(query: Expr[Any] | Col[Any] | str, *, config: str | None = None) -> Expr[str]: ...
```

Emits `plainto_tsquery([<config>, ]<query>)`.

### `phraseto_tsquery` {#phraseto_tsquery}

```python title="signature"
def phraseto_tsquery(query: Expr[Any] | Col[Any] | str, *, config: str | None = None) -> Expr[str]: ...
```

Emits `phraseto_tsquery([<config>, ]<query>)`.

### `websearch_to_tsquery` {#websearch_to_tsquery}

```python title="signature"
def websearch_to_tsquery(query: Expr[Any] | Col[Any] | str, *, config: str | None = None) -> Expr[str]: ...
```

Emits `websearch_to_tsquery([<config>, ]<query>)`.

### `ts_rank` {#ts_rank}

```python title="signature"
def ts_rank(vector: Expr[Any] | Col[Any], query: Expr[Any] | Col[Any]) -> Expr[float]: ...
```

Emits `ts_rank(<vector>, <query>)`.

### `ts_rank_cd` {#ts_rank_cd}

```python title="signature"
def ts_rank_cd(vector: Expr[Any] | Col[Any], query: Expr[Any] | Col[Any]) -> Expr[float]: ...
```

Emits `ts_rank_cd(<vector>, <query>)` (cover-density ranking).

---

## JSONB & SQL/JSON Helpers

### `jsonb_path_exists` {#jsonb_path_exists}

```python title="signature"
def jsonb_path_exists(
    target: Expr[Any] | Col[Any],
    path: str | Expr[str],
    *,
    vars: JsonObject | Expr[Any] | None = None,
    silent: bool = False,
) -> Expr[bool]: ...
```

Emits `jsonb_path_exists(<target>, <path>[, <vars>[, <silent>]])`.

### `jsonb_path_match` {#jsonb_path_match}

```python title="signature"
def jsonb_path_match(
    target: Expr[Any] | Col[Any],
    path: str | Expr[str],
    *,
    vars: JsonObject | Expr[Any] | None = None,
    silent: bool = False,
) -> Expr[bool | None]: ...
```

Emits `jsonb_path_match(<target>, <path>[, <vars>[, <silent>]])`.

### `jsonb_path_query_array` {#jsonb_path_query_array}

```python title="signature"
def jsonb_path_query_array(
    target: Expr[Any] | Col[Any],
    path: str | Expr[str],
    *,
    vars: JsonObject | Expr[Any] | None = None,
    silent: bool = False,
) -> Expr[JsonValue]: ...
```

Emits `jsonb_path_query_array(<target>, <path>[, <vars>[, <silent>]])`.

### `jsonb_path_query_first` {#jsonb_path_query_first}

```python title="signature"
def jsonb_path_query_first(
    target: Expr[Any] | Col[Any],
    path: str | Expr[str],
    *,
    vars: JsonObject | Expr[Any] | None = None,
    silent: bool = False,
) -> Expr[JsonValue]: ...
```

Emits `jsonb_path_query_first(<target>, <path>[, <vars>[, <silent>]])`.

### `table_row` {#table_row}

```python title="signature"
def table_row(target: type[Table]) -> Expr[JsonObject]: ...
```

References a whole-row composite value (`<table>`) for use with `row_to_json(...)` or `to_jsonb(...)`.

### `row_to_json` {#row_to_json}

```python title="signature"
def row_to_json(target: type[Table] | Expr[Any]) -> Expr[JsonObject]: ...
```

Emits `row_to_json(<target>)`.

### `to_jsonb` {#to_jsonb}

```python title="signature"
def to_jsonb(target: type[Table] | Expr[Any]) -> Expr[JsonValue]: ...
```

Emits `to_jsonb(<target>)`.

### `json_object` {#json_object}

```python title="signature"
def json_object(**pairs: Expr[Any] | Col[Any] | PgValue) -> Expr[JsonObject]: ...
```

Emits SQL/JSON `json_build_object(k1, v1, ...)` from keyword pairs.

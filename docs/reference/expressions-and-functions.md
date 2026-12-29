# Expressions & Functions

Typed SQL expression builders, aggregates, grouping sets, window functions, PostgreSQL full-text search, and JSONB / SQL-JSON helpers.

See [Analytics Revenue Report](../story/11_analytics_revenue_report.md), [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md), and [Column Types & DDL](../story/04_column_types_and_ddl.md).

---

## Core Expressions & Operators

### `fn` {#fn}

<!-- dorm:sig pgdorm:fn -->
<!-- /dorm:sig -->

Submodule namespace (`pgd.fn` / `pgdorm.fn`) exporting SQL scalar functions, aggregates, window functions & frame bounds, grouping sets, full-text search functions, and session identity functions.

### `Expr` {#Expr}

<!-- dorm:sig pgdorm:Expr -->
<!-- /dorm:sig -->

Typed SQL expression node backed by `ExprNode`. Supports Python comparison (`==`, `!=`, `<`, `<=`, `>`, `>=`), arithmetic (`+`, `-`, `*`, `/`), boolean (`&`, `|`, `~`), aliasing (`.alias(...)`), ordering, and `.over(...)` window clauses. `.in_any(...)` compiles to constant-shape `= ANY($1)`.

### `OrderSpec` {#OrderSpec}

<!-- dorm:sig pgdorm.typing:OrderSpec -->
<!-- /dorm:sig -->

Ordering specification produced by `.asc(...)` or `.desc(...)` on a `Col` or `Expr`, passed to `Select.order_by(...)`, `Index(...)`, or window/aggregate `order_by=`.

### `escape_like` {#escape_like}

<!-- dorm:sig pgdorm.fn:escape_like -->
<!-- /dorm:sig -->

Escapes `%`, `_`, and the escape character (`\` by default) in user-supplied strings before embedding them in a PostgreSQL `LIKE` / `ILIKE` pattern. Used automatically by `Col.startswith(...)`, `Col.endswith(...)`, and string `Col.contains(...)`.

### `concat_template` {#concat_template}

<!-- dorm:sig pgdorm.fn:concat_template -->
<!-- /dorm:sig -->

Compiles a PEP 750 template literal (`t"..."`) into a parameterized PostgreSQL string concatenation expression (`||`), binding interpolated Python values and SQL expressions safely without string interpolation. Pairs with `Col.like_template(t"...")` and `Col.ilike_template(t"...")`.

### `ParamRef` {#ParamRef}

<!-- dorm:sig pgdorm.typing:ParamRef -->
<!-- /dorm:sig -->

Named typed parameter placeholder returned by `param(...)` for use with `prepare(...)`.

### `param` {#param}

<!-- dorm:sig pgdorm:param -->
<!-- /dorm:sig -->

Declares a named bind parameter placeholder for `prepare(...)`.

### `lit` {#lit}

<!-- dorm:sig pgdorm:lit -->
<!-- /dorm:sig -->

Wraps a Python value as a bound SQL expression parameter.

### `func` {#func}

<!-- dorm:sig pgdorm:func -->
<!-- /dorm:sig -->

Helper for calling arbitrary PostgreSQL SQL functions (e.g., `pgd.func("lower", Guest.email)`, `pgd.func("date_trunc", "day", Booking.created_at)`).

### `cast` {#cast}

<!-- dorm:sig pgdorm:cast -->
<!-- /dorm:sig -->

Emits `cast(<expr> AS <pg_type>)`. Pass a direct Python type (e.g., `pgd.cast(expr, int)`), or a SQL type name string / `CustomType` (e.g., `"INTEGER"`, `"NUMERIC(10, 2)"`) with a required `returns=` Python type.

### `case` {#case}

<!-- dorm:sig pgdorm:case -->
<!-- /dorm:sig -->

Emits a SQL `CASE WHEN ... THEN ... ELSE ... END` expression.

### `extract` {#extract}

<!-- dorm:sig pgdorm.fn:extract -->
<!-- /dorm:sig -->

Emits `extract(<field> FROM <source>)`.

### `now` {#now}

<!-- dorm:sig pgdorm.fn:now -->
<!-- /dorm:sig -->

Emits PostgreSQL `now()` returning `TIMESTAMPTZ`.

### `tuple_` {#tuple_}

<!-- dorm:sig pgdorm:tuple_ -->
<!-- /dorm:sig -->

Builds a SQL row-value tuple `(a, b, ...)` for keyset pagination comparisons (`tuple_(Booking.created_at, Booking.booking_id) > (last_ts, last_id)`). See [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

### `and_` {#and_}

<!-- dorm:sig pgdorm:and_ -->
<!-- /dorm:sig -->

Combines boolean expressions with SQL `AND`.

### `or_` {#or_}

<!-- dorm:sig pgdorm:or_ -->
<!-- /dorm:sig -->

Combines boolean expressions with SQL `OR`.

### `coalesce` {#coalesce}

<!-- dorm:sig pgdorm.fn:coalesce -->
<!-- /dorm:sig -->

Emits `coalesce(arg1, arg2, ...)`.

### `nullif` {#nullif}

<!-- dorm:sig pgdorm.fn:nullif -->
<!-- /dorm:sig -->

Emits `nullif(a, b)`.

### `greatest` {#greatest}

<!-- dorm:sig pgdorm.fn:greatest -->
<!-- /dorm:sig -->

Emits `greatest(arg1, arg2, ...)`.

### `least` {#least}

<!-- dorm:sig pgdorm.fn:least -->
<!-- /dorm:sig -->

Emits `least(arg1, arg2, ...)`.

### `lower` {#lower}

<!-- dorm:sig pgdorm.fn:lower -->
<!-- /dorm:sig -->

Emits `lower(<expr>)` for text lowercase conversion.

### `upper` {#upper}

<!-- dorm:sig pgdorm.fn:upper -->
<!-- /dorm:sig -->

Emits `upper(<expr>)` for text uppercase conversion.

### `round` {#round}

<!-- dorm:sig pgdorm.fn:round -->
<!-- /dorm:sig -->

Emits `round(<expr>)` or two-argument `round(<expr>, <digits>)` (numeric expressions only; PostgreSQL rejects 2-arg `round` on `double precision`).

---

## Aggregates & Grouping Sets

### `count` {#count}

<!-- dorm:sig pgdorm.fn:count -->
<!-- /dorm:sig -->

Emits `count(*)` (when `col is None`) or `count([DISTINCT] <col>) [FILTER (WHERE <filter>)]`.

### `sum` {#sum}

<!-- dorm:sig pgdorm.fn:sum -->
<!-- /dorm:sig -->

Emits `sum([DISTINCT] <col>)`.

### `avg` {#avg}

<!-- dorm:sig pgdorm.fn:avg -->
<!-- /dorm:sig -->

Emits `avg([DISTINCT] <col>)`.

### `min` {#min}

<!-- dorm:sig pgdorm.fn:min -->
<!-- /dorm:sig -->

Emits `min(<col>)`.

### `max` {#max}

<!-- dorm:sig pgdorm.fn:max -->
<!-- /dorm:sig -->

Emits `max(<col>)`.

### `array_agg` {#array_agg}

<!-- dorm:sig pgdorm.fn:array_agg -->
<!-- /dorm:sig -->

Emits `array_agg([DISTINCT] <expr> [ORDER BY ...]) [FILTER (WHERE ...)]`.

### `string_agg` {#string_agg}

<!-- dorm:sig pgdorm.fn:string_agg -->
<!-- /dorm:sig -->

Emits `string_agg([DISTINCT] <expr>, <sep> [ORDER BY ...]) [FILTER (WHERE ...)]`.

### `bool_and` {#bool_and}

<!-- dorm:sig pgdorm.fn:bool_and -->
<!-- /dorm:sig -->

Emits `bool_and(<expr>) [FILTER (WHERE ...)]`.

### `bool_or` {#bool_or}

<!-- dorm:sig pgdorm.fn:bool_or -->
<!-- /dorm:sig -->

Emits `bool_or(<expr>) [FILTER (WHERE ...)]`.

### `percentile_cont` {#percentile_cont}

<!-- dorm:sig pgdorm.fn:percentile_cont -->
<!-- /dorm:sig -->

Emits the ordered-set aggregate `percentile_cont(<fraction>) WITHIN GROUP (ORDER BY ...)`.

### `percentile_disc` {#percentile_disc}

<!-- dorm:sig pgdorm.fn:percentile_disc -->
<!-- /dorm:sig -->

Emits the ordered-set aggregate `percentile_disc(<fraction>) WITHIN GROUP (ORDER BY ...)`.

### `rollup` {#rollup}

<!-- dorm:sig pgdorm.fn:rollup -->
<!-- /dorm:sig -->

Produces a `ROLLUP(...)` grouping specification for `Select.group_by(...)`. See [Analytics Revenue Report](../story/11_analytics_revenue_report.md).

### `cube` {#cube}

<!-- dorm:sig pgdorm.fn:cube -->
<!-- /dorm:sig -->

Produces a `CUBE(...)` grouping specification for `Select.group_by(...)`.

### `grouping_sets` {#grouping_sets}

<!-- dorm:sig pgdorm.fn:grouping_sets -->
<!-- /dorm:sig -->

Produces a `GROUPING SETS ((...), ...)` specification for `Select.group_by(...)`.

### `grouping` {#grouping}

<!-- dorm:sig pgdorm.fn:grouping -->
<!-- /dorm:sig -->

Emits PostgreSQL `grouping(...)` bitmask expression for distinguishing subtotal rows.

### `GroupBySpec` {#GroupBySpec}

<!-- dorm:sig pgdorm.typing:GroupBySpec -->
<!-- /dorm:sig -->

Structured grouping-set specification returned by `rollup(...)`, `cube(...)`, and `grouping_sets(...)`.

---

## Window Functions & Frames

### `row_number` {#row_number}

<!-- dorm:sig pgdorm.fn:row_number -->
<!-- /dorm:sig -->

Emits `row_number()`. Chain with `.over(...)`.

### `rank` {#rank}

<!-- dorm:sig pgdorm.fn:rank -->
<!-- /dorm:sig -->

Emits `rank()`. Chain with `.over(...)`.

### `dense_rank` {#dense_rank}

<!-- dorm:sig pgdorm.fn:dense_rank -->
<!-- /dorm:sig -->

Emits `dense_rank()`. Chain with `.over(...)`.

### `percent_rank` {#percent_rank}

<!-- dorm:sig pgdorm.fn:percent_rank -->
<!-- /dorm:sig -->

Emits `percent_rank()` (relative rank in `[0.0, 1.0]`). Chain with `.over(...)`.

### `cume_dist` {#cume_dist}

<!-- dorm:sig pgdorm.fn:cume_dist -->
<!-- /dorm:sig -->

Emits `cume_dist()` (cumulative distribution in `(0.0, 1.0]`). Chain with `.over(...)`.

### `ntile` {#ntile}

<!-- dorm:sig pgdorm.fn:ntile -->
<!-- /dorm:sig -->

Emits `ntile(<buckets>)` (divides each window partition into equal-sized buckets numbered `1..buckets`). Chain with `.over(...)`.

### `lag` {#lag}

<!-- dorm:sig pgdorm.fn:lag -->
<!-- /dorm:sig -->

Emits `lag(<expr>, <offset>, <default>)`. Chain with `.over(...)`.

### `lead` {#lead}

<!-- dorm:sig pgdorm.fn:lead -->
<!-- /dorm:sig -->

Emits `lead(<expr>, <offset>, <default>)`. Chain with `.over(...)`.

### `first_value` {#first_value}

<!-- dorm:sig pgdorm.fn:first_value -->
<!-- /dorm:sig -->

Emits `first_value(<expr>)`. Chain with `.over(...)`.

### `last_value` {#last_value}

<!-- dorm:sig pgdorm.fn:last_value -->
<!-- /dorm:sig -->

Emits `last_value(<expr>)`. Chain with `.over(...)`.

### `nth_value` {#nth_value}

<!-- dorm:sig pgdorm.fn:nth_value -->
<!-- /dorm:sig -->

Emits `nth_value(<expr>, <n>)` (value evaluated at the 1-based row `<n>` of the window frame). Chain with `.over(...)`.

### `WindowFrame` {#WindowFrame}

<!-- dorm:sig pgdorm.typing:WindowFrame -->
<!-- /dorm:sig -->

Window frame clause passed to `Expr.over(frame=...)`.

### `FrameUnits` {#FrameUnits}

<!-- dorm:sig pgdorm.typing:FrameUnits -->
<!-- /dorm:sig -->

Window frame mode (`ROWS`, `RANGE`, or `GROUPS`).

### `FrameBound` {#FrameBound}

<!-- dorm:sig pgdorm.typing:FrameBound -->
<!-- /dorm:sig -->

Start or end boundary of a `WindowFrame`.

### `rows_between` {#rows_between}

<!-- dorm:sig pgdorm.fn:rows_between -->
<!-- /dorm:sig -->

Constructs a `ROWS BETWEEN <start> AND <end>` window frame.

### `range_between` {#range_between}

<!-- dorm:sig pgdorm.fn:range_between -->
<!-- /dorm:sig -->

Constructs a `RANGE BETWEEN <start> AND <end>` window frame, supporting `FrameBoundKind` anchors as well as `(int | timedelta | Decimal | float, FrameOffsetDir)` offset bounds (e.g. `RANGE BETWEEN $1 PRECEDING AND CURRENT ROW` for rolling time windows).

### `groups_between` {#groups_between}

<!-- dorm:sig pgdorm.fn:groups_between -->
<!-- /dorm:sig -->

Constructs a `GROUPS BETWEEN <start> AND <end>` window frame.

---

## Full-Text Search

### `to_tsvector` {#to_tsvector}

<!-- dorm:sig pgdorm.fn:to_tsvector -->
<!-- /dorm:sig -->

Emits `to_tsvector([<config>, ]<document>)`.

### `to_tsquery` {#to_tsquery}

<!-- dorm:sig pgdorm.fn:to_tsquery -->
<!-- /dorm:sig -->

Emits `to_tsquery([<config>, ]<query>)`.

### `plainto_tsquery` {#plainto_tsquery}

<!-- dorm:sig pgdorm.fn:plainto_tsquery -->
<!-- /dorm:sig -->

Emits `plainto_tsquery([<config>, ]<query>)`.

### `ts_headline` {#ts_headline}

<!-- dorm:sig pgdorm.fn:ts_headline -->
<!-- /dorm:sig -->

Emits PostgreSQL `ts_headline([<config>::regconfig, ]<document>, <query>[, <options>])` to highlight full-text search matches. See [Extensions, Typed JSONB & Temporal Constraints](../guide/extensions-and-jsonb.md).

### `phraseto_tsquery` {#phraseto_tsquery}

<!-- dorm:sig pgdorm.fn:phraseto_tsquery -->
<!-- /dorm:sig -->

Emits `phraseto_tsquery([<config>, ]<query>)`.

### `websearch_to_tsquery` {#websearch_to_tsquery}

<!-- dorm:sig pgdorm.fn:websearch_to_tsquery -->
<!-- /dorm:sig -->

Emits `websearch_to_tsquery([<config>, ]<query>)`.

### `ts_rank` {#ts_rank}

<!-- dorm:sig pgdorm.fn:ts_rank -->
<!-- /dorm:sig -->

Emits `ts_rank(<vector>, <query>)`.

### `ts_rank_cd` {#ts_rank_cd}

<!-- dorm:sig pgdorm.fn:ts_rank_cd -->
<!-- /dorm:sig -->

Emits `ts_rank_cd(<vector>, <query>)` (cover-density ranking).

### `setweight` {#setweight}

<!-- dorm:sig pgdorm.fn:setweight -->
<!-- /dorm:sig -->

Emits PostgreSQL `setweight(<vector>, <weight>)` assigning a typed `LexemeWeight` (`A`, `B`, `C`, or `D`) to a `tsvector` expression.

### `tsvector_concat` {#tsvector_concat}

<!-- dorm:sig pgdorm.fn:tsvector_concat -->
<!-- /dorm:sig -->

Concatenates two or more `tsvector` expressions with PostgreSQL's `||` operator (combining weighted document sections cleanly for full-text ranking).

### `LexemeWeight` {#LexemeWeight}

<!-- dorm:sig pgdorm.typing:LexemeWeight -->
<!-- /dorm:sig -->

Strict `StrEnum` of PostgreSQL full-text lexeme weights (`A`, `B`, `C`, `D`) accepted by `pgd.fn.setweight(...)`.

---

## Session Identity & System Columns

### `current_user` {#current_user}

<!-- dorm:sig pgdorm.fn:current_user -->
<!-- /dorm:sig -->

Emits PostgreSQL's parentheseless `CURRENT_USER` expression (active privilege role inside the current transaction). See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `session_user` {#session_user}

<!-- dorm:sig pgdorm.fn:session_user -->
<!-- /dorm:sig -->

Emits PostgreSQL's parentheseless `SESSION_USER` expression (original connection login role). See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `current_role` {#current_role}

<!-- dorm:sig pgdorm.fn:current_role -->
<!-- /dorm:sig -->

Emits PostgreSQL's parentheseless `CURRENT_ROLE` expression (synonym for `CURRENT_USER`). See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `current_schema` {#current_schema}

<!-- dorm:sig pgdorm.fn:current_schema -->
<!-- /dorm:sig -->

Emits PostgreSQL's parentheseless `CURRENT_SCHEMA` expression (first existing schema on `search_path`, or `NULL`). See [Locks, PgBouncer & Recovery](../migrations/05_locks_pgbouncer_recovery.md).

### `current_catalog` {#current_catalog}

<!-- dorm:sig pgdorm.fn:current_catalog -->
<!-- /dorm:sig -->

Emits PostgreSQL's parentheseless `CURRENT_CATALOG` expression (current database name). See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `xmax` {#xmax}

<!-- dorm:sig pgdorm:xmax -->
<!-- /dorm:sig -->

Typed `Col[int]` referencing PostgreSQL's hidden `xmax` MVCC system column (`0` on newly inserted rows; non-zero when updated or row-locked). See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md).

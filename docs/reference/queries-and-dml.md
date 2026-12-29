# Queries & DML

`pgdorm` compiles typed Python query and DML builders into deterministic PostgreSQL SQL and a `ShapeHash` — with zero raw SQL execution.

See [Patch & Returning](../story/02_patch_and_returning.md), [Bulk Insert & Upsert](../story/03_bulk_insert_and_upsert.md), [Joins & Folios](../story/05_joins_and_folios.md), [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md), and [Staging & Merge Import](../story/13_staging_and_merge_import.md).

---

## SELECT Builders

### `select` {#select}

<!-- dorm:sig pgdorm:select -->
<!-- /dorm:sig -->

Starts a typed `SELECT` query targeting a `Table`, `TableAlias`, or `CteTarget`.

### `select_expr` {#select_expr}

<!-- dorm:sig pgdorm:select_expr -->
<!-- /dorm:sig -->

Starts a table-less `SELECT <expr>, ...` query (e.g., `select_expr(now())` or scalar function calls), returning `ResultRow` instances.

### `unnest` {#unnest}

<!-- dorm:sig pgdorm:unnest -->
<!-- /dorm:sig -->

Builds a typed inline `unnest($1::T[], ...) WITH ORDINALITY AS <alias>(..., ord)` relation (`UnnestSource`) for `SELECT`, `JOIN`, or `UPDATE ... FROM` with constant SQL shape regardless of batch size.

### `Select` {#Select}

<!-- dorm:sig pgdorm.typing:Select -->
<!-- /dorm:sig -->

Immutable `SELECT` query builder. Every fluent method returns a new `Select` instance. Enforces FK join hygiene (`JoinLintError` on ambiguous or unindexed FKs unless `.allow_seq_scan(reason=...)` is declared).

Use `.select_except(*cols)` on a `Table` or `TypeTable` query to project every column except the excluded ones in declaration order (returns `Select[ResultRow]`; raises `QueryBuildError` on non-column arguments, columns not belonging to the target table, non-table sources, or excluding every column).

Use `.include(pgd.include(...), ...)` to attach 1:N or M:N child collections (and nest arbitrary depths via `pgd.include(Parent).include(pgd.include(Child, ...))`) in a single round trip with zero Cartesian row explosion.

Use `.into(Model)` to hydrate into any `@dataclass`, `NamedTuple`, or Pydantic `BaseModel` — including nested DTO containers, Pydantic `validation_alias` / `AliasChoices` / `by_name=True` field matching, and embedded `pgd.Table` / `pgd.TypeTable` fields (regular, STI polymorphic, and repeated `Table.alias(...)` roles) at any nesting depth. Outer-joined tables (`LEFT`/`RIGHT`/`FULL`, or inner joins chained after an outer join) must be annotated `T | None`; unreferenced bridge tables are omitted from `SELECT`. See [Cookbook · FastAPI Nested Endpoints](../cookbook/fastapi_nested_endpoints.md).

### `include` {#include}

<!-- dorm:sig pgdorm:include -->
<!-- /dorm:sig -->

Constructs a composable `IncludeBuilder` for `Select.include(...)`, supporting 1:N foreign-key children, M:N `through=` bridge tables, custom `on=` predicates, `where=` filters, `order_by=`, per-parent `limit=`, and arbitrary multi-level nesting via `.include(...)` in 1 RTT (both native binary `record[]` hydration and `JsonMode.SERVER`).

### `IncludeBuilder` {#IncludeBuilder}

<!-- dorm:sig pgdorm.typing:IncludeBuilder -->
<!-- /dorm:sig -->

Immutable composable child-collection tree returned by `pgd.include(...)` and passed to `Select.include(...)` or nested via `IncludeBuilder.include(...)`.

---

## INSERT, UPDATE, DELETE & MERGE

### `insert` {#insert}

<!-- dorm:sig pgdorm:insert -->
<!-- /dorm:sig -->

Starts a single-row `INSERT INTO <table>` builder (or, when passed a sequence of `Table` / `Create[T]` rows, a constant-shape `UNNEST` `InsertMany[T]` builder).

### `Insert` {#Insert}

<!-- dorm:sig pgdorm.typing:Insert -->
<!-- /dorm:sig -->

Single-row `INSERT` builder with `ON CONFLICT DO NOTHING / DO UPDATE / DO SELECT` and `RETURNING` support.

### `InsertFromSelect` {#InsertFromSelect}

<!-- dorm:sig pgdorm.typing:InsertFromSelect -->
<!-- /dorm:sig -->

`INSERT INTO <table> (...) SELECT ...` builder produced by `Insert.from_select(...)`.

### `insert_many` {#insert_many}

<!-- dorm:sig pgdorm:insert_many -->
<!-- /dorm:sig -->

Starts a constant-shape bulk `INSERT` using PostgreSQL `UNNEST(...) WITH ORDINALITY ORDER BY u.ord` so any batch size shares one prepared statement. See [Bulk Insert & Upsert](../story/03_bulk_insert_and_upsert.md).

### `InsertMany` {#InsertMany}

<!-- dorm:sig pgdorm.typing:InsertMany -->
<!-- /dorm:sig -->

Bulk `UNNEST`-backed `INSERT` builder.

### `update` {#update}

<!-- dorm:sig pgdorm:update -->
<!-- /dorm:sig -->

Starts an `UPDATE <table>` builder. Raises `UnsafeDmlError` on compile/execute if neither `.where(...)` nor `.allow_full_table(reason=...)` is called.

### `update_many` {#update_many}

<!-- dorm:sig pgdorm:update_many -->
<!-- /dorm:sig -->

Builds a constant-shape bulk `UPDATE <table> SET ... FROM unnest($1::..., ...) AS _u(...) WHERE ...` statement from a sequence of row dicts or models, keeping SQL shape hash and prepared-statement cache usage O(1) regardless of batch size.

### `Update` {#Update}

<!-- dorm:sig pgdorm.typing:Update -->
<!-- /dorm:sig -->

Immutable `UPDATE` builder supporting `SET`, `Patch[T]`, `FROM` (tables, `Table.alias(...)` self-joins, and CTEs), and `RETURNING OLD.* / NEW.*`.

### `Assign` {#Assign}

<!-- dorm:sig pgdorm.typing:Assign -->
<!-- /dorm:sig -->

Column assignment pair constructed with `pgt.Assign(column=..., value=...)` and passed to `Update.set(...)` or `Insert.on_conflict_do_update(assignments=(...))`.

### `delete` {#delete}

<!-- dorm:sig pgdorm:delete -->
<!-- /dorm:sig -->

Starts a `DELETE FROM <table>` builder. Raises `UnsafeDmlError` if neither `.where(...)` nor `.allow_full_table(reason=...)` is called.

### `truncate` {#truncate}

<!-- dorm:sig pgdorm:truncate -->
<!-- /dorm:sig -->

Builds a `TRUNCATE <table>` statement strictly restricted to temporary (`temp=pgd.enums.OnCommit.*`, `pg_temp`) tables. Refuses permanent tables at compile time with `QueryBuildError`. See [Graph Topology & Paths](../cookbook/graph-topology-and-paths.md).

### `Delete` {#Delete}

<!-- dorm:sig pgdorm.typing:Delete -->
<!-- /dorm:sig -->

Immutable `DELETE` builder supporting `USING` (tables, `Table.alias(...)` self-joins, and CTEs) and `RETURNING`.

### `merge` {#merge}

<!-- dorm:sig pgdorm:merge -->
<!-- /dorm:sig -->

Starts a `MERGE INTO <target>` builder. See [Staging & Merge Import](../story/13_staging_and_merge_import.md).

### `Merge` {#Merge}

<!-- dorm:sig pgdorm.typing:Merge -->
<!-- /dorm:sig -->

Immutable `MERGE` builder supporting table, `SELECT`, or `UNNEST` sources and `RETURNING merge_action(), ...`.

### `merge_action` {#merge_action}

<!-- dorm:sig pgdorm.fn:merge_action -->
<!-- /dorm:sig -->

Emits PostgreSQL's `merge_action()` expression inside `Merge.returning(...)` (`'INSERT'`, `'UPDATE'`, or `'DELETE'`).

---

## RETURNING & Conflict References

### `excluded` {#excluded}

<!-- dorm:sig pgdorm:excluded -->
<!-- /dorm:sig -->

References `EXCLUDED.<column>` inside `Insert.on_conflict_do_update(...)` and `InsertMany.on_conflict_do_update(...)`.

### `old` {#old}

<!-- dorm:sig pgdorm:old -->
<!-- /dorm:sig -->

References `OLD.<column>` inside `Update.returning(...)`, `Delete.returning(...)`, or `Merge.returning(...)`. See [Patch & Returning](../story/02_patch_and_returning.md).

### `new` {#new}

<!-- dorm:sig pgdorm:new -->
<!-- /dorm:sig -->

References `NEW.<column>` inside `Insert.returning(...)`, `Update.returning(...)`, or `Merge.returning(...)`.

### `Returning` {#Returning}

<!-- dorm:sig pgdorm.typing:Returning -->
<!-- /dorm:sig -->

Sentinel/type namespace representing `RETURNING` projections on DML statements (`INSERT`, `UPDATE`, `DELETE`, `MERGE`). Call `.into(Model)` to hydrate returned rows into a `@dataclass`, `NamedTuple`, or Pydantic `BaseModel`: `.returning(Table).into(Model)` validates fields against `Table` and automatically narrows `RETURNING` to the DTO's declared columns (or expands embedded `Table` fields), while `.returning(col1, col2).into(Model)` hydrates explicit columns/expressions by name.

### `ReturningRef` {#ReturningRef}

<!-- dorm:sig pgdorm.typing:ReturningRef -->
<!-- /dorm:sig -->

Typed reference to a column, `old(col)`, `new(col)`, or expression returned by a DML `RETURNING` clause.

---

## CTEs, LATERAL, Set Operations & Subqueries

### `Shape` {#Shape}

<!-- dorm:sig pgdorm:Shape -->
<!-- /dorm:sig -->

Schema-less, PK-less typed column shape (`class MyShape(pgd.Shape): ...`) for CTEs (`pgd.cte(MyShape, ...)` / `pgd.recursive_cte(MyShape, ...)`), correlated `LATERAL` subqueries (`pgd.lateral(MyShape, ...)`), and set-returning table functions (`pgd.unnest(MyShape, ...)` / `pgd.func(..., returns=MyShape)`). Exposes typed `Col[T]` attributes directly (`MyShape.col`) and supports aliasing via `MyShape.alias("alias")`. See [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md).

### `ShapeAlias` {#ShapeAlias}

<!-- dorm:sig pgdorm.typing:ShapeAlias -->
<!-- /dorm:sig -->

Aliased reference to a concrete `Shape` returned by `MyShape.alias("alias")` (or `ShapeAlias(MyShape, "alias")`) when the same shape appears multiple times in a query.

### `ShapeMeta` {#ShapeMeta}

<!-- dorm:sig pgdorm.typing:ShapeMeta -->
<!-- /dorm:sig -->

Metaclass for `pgd.Shape` subclasses that builds `ShapeInfo` metadata and binds typed `Col[T]` descriptors on class creation.

### `cte` {#cte}

<!-- dorm:sig pgdorm:cte -->
<!-- /dorm:sig -->

Defines a named Common Table Expression (`WITH <name> AS [NOT] MATERIALIZED (...)`). Returns `WriteCte` when wrapping a DML statement (`Insert`/`Update`/`Delete`/`Merge`), or `Cte` for read queries.

### `recursive_cte` {#recursive_cte}

<!-- dorm:sig pgdorm:recursive_cte -->
<!-- /dorm:sig -->

Defines a `WITH RECURSIVE` CTE with optional SQL-standard `SEARCH DEPTH/BREADTH FIRST` (`SearchClause`) and `CYCLE` (`CycleClause`) detection clauses. See [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md).

### `SearchClause` {#SearchClause}

<!-- dorm:sig pgdorm:SearchClause -->
<!-- /dorm:sig -->

Typed `SEARCH DEPTH/BREADTH FIRST BY <cols> SET <set_col>` clause passed to `pgd.recursive_cte(..., search=pgd.SearchClause(...))`. See [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md).

### `CycleClause` {#CycleClause}

<!-- dorm:sig pgdorm:CycleClause -->
<!-- /dorm:sig -->

Typed `CYCLE <cols> SET <set_col> USING <using_col>` cycle-detection clause passed to `pgd.recursive_cte(..., cycle=pgd.CycleClause(...))`. See [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md).

### `Cte` {#Cte}

<!-- dorm:sig pgdorm.typing:Cte -->
<!-- /dorm:sig -->

Read-only CTE definition. Access projected columns via typed subscript handles (`my_cte[Table.col]` or `my_cte[aliased_expr]`), and recursive metadata via `.search_col`, `.cycle_flag`, and `.cycle_path`. Pass the CTE to `pgd.with_(my_cte, query=...)` and specify explicit `.columns(...)` when selecting from it (`pgd.select(my_cte).columns(my_cte[Table.col])`).

### `WriteCte` {#WriteCte}

<!-- dorm:sig pgdorm.typing:WriteCte -->
<!-- /dorm:sig -->

Data-modifying CTE wrapping an `Insert`, `Update`, `Delete`, or `Merge` with `RETURNING`.

### `CteRef` {#CteRef}

<!-- dorm:sig pgdorm.typing:CteRef -->
<!-- /dorm:sig -->

Self-reference handle passed into the `step` callback of `recursive_cte(...)`.

### `CteTarget` {#CteTarget}

<!-- dorm:sig pgdorm.typing:CteTarget -->
<!-- /dorm:sig -->

Protocol satisfied by `Cte`, `WriteCte`, and `CteRef` when used as a `FROM` or `JOIN` target.

### `KeyedFixpointPlan` {#KeyedFixpointPlan}

<!-- dorm:sig pgdorm.typing:KeyedFixpointPlan -->
<!-- /dorm:sig -->

Compiled pure-SQL plan executed by [`Transaction.iterate_keyed(...)`](runtime-and-pool.md#Transaction) for `USING KEY` fixpoint recursion over a keyed `pg_temp` state table (`temp=pgd.enums.OnCommit.DROP` + `pgd.pk()`). Bundles temp-table DDL, optional reset/seed statements, and per-round DML statements whose `rows_affected` sum (`tracked_indices`) drives convergence until `0`. Declare `state_table` with `temp=pgd.enums.OnCommit.DROP` for PgBouncer `PoolMode.TRANSACTION` compatibility. See [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md).

### `KeyedSeed` {#KeyedSeed}

<!-- dorm:sig pgdorm.typing:KeyedSeed -->
<!-- /dorm:sig -->

Seed statement union accepted by `Transaction.iterate_keyed(..., seed=...)`. Read queries (`Select`, `SetOp`, `WithQuery`) are automatically wrapped in `INSERT INTO <state_table> SELECT ...`; DML `Executable` values (such as `pgd.insert_many(state_table, ...)`) must target `state_table`. Pass `seed=None` to continue from rows already staged in `state_table`.

### `KeyedStepInput` {#KeyedStepInput}

<!-- dorm:sig pgdorm.typing:KeyedStepInput -->
<!-- /dorm:sig -->

Per-round step input accepted by `Transaction.iterate_keyed(..., step=...)`: a DML `Executable`, a non-empty sequence of `Executable` statements, or a callable `state_table -> Executable | Sequence[Executable]` containing at least one DML statement targeting `state_table` so convergence can be detected via `rows_affected == 0`.

### `with_` {#with_}

<!-- dorm:sig pgdorm:with_ -->
<!-- /dorm:sig -->

Attaches one or more CTEs to a main query. Returns `WithQuery[RetT]` (a `ReadQuery`) when all CTEs and `query` are read-only, or `WriteWithQuery[RetT]` (an `Executable`) when any CTE or `query` writes.

### `WithQuery` {#WithQuery}

<!-- dorm:sig pgdorm.typing:WithQuery -->
<!-- /dorm:sig -->

Read-only `WITH ... SELECT ...` query accepted by `Pool`, `ReadPool`, `Transaction`, and `ReadTransaction`.

### `WriteWithQuery` {#WriteWithQuery}

<!-- dorm:sig pgdorm.typing:WriteWithQuery -->
<!-- /dorm:sig -->

Data-modifying `WITH ...` query accepted by `Pool` and `Transaction` (statically rejected by `ReadPool` / `ReadTransaction`).

### `lateral` {#lateral}

<!-- dorm:sig pgdorm:lateral -->
<!-- /dorm:sig -->

Wraps a correlated `Select` as a `LATERAL (...) AS <alias>` join source.

### `LateralSubquery` {#LateralSubquery}

<!-- dorm:sig pgdorm.typing:LateralSubquery -->
<!-- /dorm:sig -->

Correlated lateral subquery descriptor passed to `Select.join_lateral(...)`. Reference its projected columns via typed subscript handles (`lat[Table.col]` or `lat[aliased_expr]`).

### `LateralJoinKind` {#LateralJoinKind}

<!-- dorm:sig pgdorm.typing:LateralJoinKind -->
<!-- /dorm:sig -->

Join kind for `Select.join_lateral(...)` (`JOIN LATERAL` or `LEFT JOIN LATERAL ... ON TRUE`).

### `JoinKind` {#JoinKind}

<!-- dorm:sig pgdorm.typing:JoinKind -->
<!-- /dorm:sig -->

Join type accepted by `Select.join(..., kind=...)`.

### `RowLockWait` {#RowLockWait}

<!-- dorm:sig pgdorm.typing:RowLockWait -->
<!-- /dorm:sig -->

Row-level lock wait policy used by `Select.for_update(nowait=..., skip_locked=...)` and `Select.for_share(nowait=..., skip_locked=...)`. See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md).

### `union` {#union}

<!-- dorm:sig pgdorm:union -->
<!-- /dorm:sig -->

Combines two compatible queries with `UNION` (deduplicating rows).

### `union_all` {#union_all}

<!-- dorm:sig pgdorm:union_all -->
<!-- /dorm:sig -->

Combines two compatible queries with `UNION ALL`.

### `intersect` {#intersect}

<!-- dorm:sig pgdorm:intersect -->
<!-- /dorm:sig -->

Combines two compatible queries with `INTERSECT`.

### `intersect_all` {#intersect_all}

<!-- dorm:sig pgdorm:intersect_all -->
<!-- /dorm:sig -->

Combines two compatible queries with `INTERSECT ALL` (preserving duplicate multiplicity). Also available fluently as `Select.intersect_all(other)`.

### `except_` {#except_}

<!-- dorm:sig pgdorm:except_ -->
<!-- /dorm:sig -->

Combines two compatible queries with `EXCEPT`.

### `except_all` {#except_all}

<!-- dorm:sig pgdorm:except_all -->
<!-- /dorm:sig -->

Combines two compatible queries with `EXCEPT ALL` (preserving duplicate multiplicity). Also available fluently as `Select.except_all(other)`.

### `SetOp` {#SetOp}

<!-- dorm:sig pgdorm.typing:SetOp -->
<!-- /dorm:sig -->

Executable set-operation query (`UNION`, `UNION ALL`, `INTERSECT`, `EXCEPT`).

### `subquery` {#subquery}

<!-- dorm:sig pgdorm:subquery -->
<!-- /dorm:sig -->

Wraps a scalar `Select` as a parenthesized scalar subquery expression.

### `exists` {#exists}

<!-- dorm:sig pgdorm:exists -->
<!-- /dorm:sig -->

Emits `EXISTS (<subquery>)`.

### `not_exists` {#not_exists}

<!-- dorm:sig pgdorm:not_exists -->
<!-- /dorm:sig -->

Emits `NOT EXISTS (<subquery>)`.

### `has` {#has}

<!-- dorm:sig pgdorm:has -->
<!-- /dorm:sig -->

Builds a correlated `EXISTS (SELECT 1 FROM <child> WHERE <fk_eq> [AND <where>])` predicate against an outer `parent` table (or alias) — composable inside `.where(...)`, `or_(...)`, `~pgd.has(...)`, `pgd.case(...)`, `UPDATE`, and `DELETE`.

### `in_subquery` {#in_subquery}

<!-- dorm:sig pgdorm:in_subquery -->
<!-- /dorm:sig -->

Emits `<lhs> IN (<subquery>)`.

### `not_in_subquery` {#not_in_subquery}

<!-- dorm:sig pgdorm:not_in_subquery -->
<!-- /dorm:sig -->

Emits `<lhs> NOT IN (<subquery>)`.

---

## Compilation, Preparation & Execution Contracts

### `compile` {#compile}

<!-- dorm:sig pgdorm:compile -->
<!-- /dorm:sig -->

Compiles any `Executable` query or DML builder without a database connection and returns its canonical `CompiledQuery`.

### `inspect_coverage` {#inspect_coverage}

<!-- dorm:sig pgdorm.testing:inspect_coverage -->
<!-- /dorm:sig -->

Statically inspects an `Executable` or `PreparedQuery` without touching PostgreSQL, returning its `SqlQueryCoverage` branch plan, shadow `probe_sql`, `probe_timing`, `unprobeable_reason`, and any `.allow_unprobeable(reason=...)` acknowledgement (`unprobeable_ack_reason`). Uses the 562 `pg_proc`-verified PostgreSQL built-in catalog to distinguish probeable queries from volatile/side-effecting statements before tests even connect to PostgreSQL.

Every query and DML builder (`Select`, `Insert`, `InsertMany`, `InsertFromSelect`, `Update`, `Delete`, `Merge`, `Returning`, `SetOp`, `WithQuery`) also exposes `.allow_unprobeable(reason="...")` to explicitly acknowledge statements that cannot be shadow-probed (such as `SKIP LOCKED`, writable CTEs, or volatile functions) when enforcing `--pgdorm-sql-cov-fail-on-unprobeable` / `--fail-on-unprobeable`. See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

### `CompiledQuery` {#CompiledQuery}

<!-- dorm:sig pgdorm.typing:CompiledQuery -->
<!-- /dorm:sig -->

Deterministic compilation output containing canonical SQL, 64-bit `shape_hash`, PostgreSQL parameter type OIDs/names, and newer-server capability flag.

### `prepare` {#prepare}

<!-- dorm:sig pgdorm:prepare -->
<!-- /dorm:sig -->

Pre-compiles a parameterized statement (using `param(...)` placeholders) once into a reusable `PreparedQuery[RetT]` (or `ReadPreparedQuery[RetT]`). See the [Prepared Queries Guide](../guide/prepared-queries.md) and [Chapter 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md).

### `PreparedQuery` {#PreparedQuery}

<!-- dorm:sig pgdorm.typing:PreparedQuery -->
<!-- /dorm:sig -->

Pre-compiled statement ready to bind named `param(...)` arguments without re-running Python AST construction.

### `ReadPreparedQuery` {#ReadPreparedQuery}

<!-- dorm:sig pgdorm.typing:ReadPreparedQuery -->
<!-- /dorm:sig -->

Read-only specialization of `PreparedQuery[RetT]` whose `.bind(...)` returns a `ReadBoundQuery[RetT]`.

### `BoundQuery` {#BoundQuery}

<!-- dorm:sig pgdorm.typing:BoundQuery -->
<!-- /dorm:sig -->

Executable statement pairing a `PreparedQuery[RetT]` with concrete parameter bindings.

### `ReadBoundQuery` {#ReadBoundQuery}

<!-- dorm:sig pgdorm.typing:ReadBoundQuery -->
<!-- /dorm:sig -->

Read-only specialization of `BoundQuery[RetT]` accepted by `ReadPool` and `ReadTransaction`.

### `Executable` {#Executable}

<!-- dorm:sig pgdorm.typing:Executable -->
<!-- /dorm:sig -->

Base type for all executable statements (reads and writes) accepted by `Pool` and `Transaction`.

### `ReadQuery` {#ReadQuery}

<!-- dorm:sig pgdorm.typing:ReadQuery -->
<!-- /dorm:sig -->

Base type for read-only queries (`Select`, `SetOp`, `WithQuery`, `ReadBoundQuery`) accepted by `ReadPool` and `ReadTransaction`.

### `ResultRow` {#ResultRow}

<!-- dorm:sig pgdorm.typing:ResultRow -->
<!-- /dorm:sig -->

Lightweight projected row (`tuple[object, ...]`) returned by `.columns(...)`, `select_expr(...)`, and custom `RETURNING` projections. Rows are plain Python tuples — access values by positional indexing or tuple unpacking (`guest_id, email = row`), or chain `.into(Model)` to hydrate into a `@dataclass`, `NamedTuple`, or Pydantic `BaseModel`. Attribute access (such as `row.title`) is not supported and raises `AttributeError`.

### `currval` {#currval}

<!-- dorm:sig pgdorm.fn:currval -->
<!-- /dorm:sig -->

References PostgreSQL `currval(pg_get_serial_sequence(...))` for an identity/serial column within a pipelined transaction.

### `CurrvalRef` {#CurrvalRef}

<!-- dorm:sig pgdorm.typing:CurrvalRef -->
<!-- /dorm:sig -->

Descriptor returned by `currval(...)`.

### `select_from_func` {#select_from_func}

<!-- dorm:sig pgdorm:select_from_func -->
<!-- /dorm:sig -->

Builds a `FuncSelect` reading rows from a PostgreSQL set-returning function (`SELECT ... FROM <func>(...) AS <alias>`), supporting `.col()`, `.columns()`, `.where()`, `.order_by()`, `.limit()`, and `.into(...)`. See [Extensions, Typed JSONB & Temporal Constraints](../guide/extensions-and-jsonb.md).

### `FuncSelect` {#FuncSelect}

<!-- dorm:sig pgdorm.typing:FuncSelect -->
<!-- /dorm:sig -->

Typed `Select` builder targeting a PostgreSQL set-returning function created by `pgd.select_from_func(...)`, exposing `.col(name, py_type)` to reference projected function output columns.

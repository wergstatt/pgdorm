# Queries & DML

`pgdorm` compiles typed Python query and DML builders into deterministic PostgreSQL 18+ SQL and a `ShapeHash` in Rust — with zero raw SQL execution.

See [Patch & Returning](../story/02_patch_and_returning.md), [Bulk Insert & Upsert](../story/03_bulk_insert_and_upsert.md), [Joins & Folios](../story/05_joins_and_folios.md), [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md), and [Staging & Merge Import](../story/13_staging_and_merge_import.md).

---

## SELECT Builders

### `select` {#select}

```python title="signature"
def select[T: Table](table: type[T] | CteTarget) -> Select[T]: ...
```

Starts a typed `SELECT` query targeting a `Table`, `TableAlias`, or `CteTarget`.

### `select_expr` {#select_expr}

```python title="signature"
def select_expr(
    first: Expr[Any] | Col[Any],
    *rest: Expr[Any] | Col[Any],
) -> Select[ResultRow]: ...
```

Starts a table-less `SELECT <expr>, ...` query (e.g., `select_expr(now())` or scalar function calls), returning `ResultRow` instances.

### `Select` {#Select}

```python title="signature"
class Select[RetT](ReadQuery[RetT]):
    def columns(self, *cols: Col[Any] | Expr[Any]) -> Select[ResultRow]: ...
    def where(self, predicate: Expr[bool]) -> Select[RetT]: ...
    def join(
        self,
        target: type[Table] | CteTarget,
        *,
        on: Expr[bool] | None = None,
        kind: JoinKind = "inner",
        require_using: bool = False,
    ) -> Select[RetT]: ...
    def join_lateral(
        self,
        sub: LateralSubquery | LateralJsonb,
        *,
        kind: LateralJoinKind = "inner",
    ) -> Select[RetT]: ...
    def allow_seq_scan(self, *, reason: str) -> Select[RetT]: ...
    def group_by(self, *items: Col[Any] | Expr[Any] | GroupBySpec) -> Select[RetT]: ...
    def having(self, predicate: Expr[bool]) -> Select[RetT]: ...
    def order_by(self, *specs: OrderSpec | Col[Any] | Expr[Any]) -> Select[RetT]: ...
    def limit(self, n: int) -> Select[RetT]: ...
    def offset(self, n: int) -> Select[RetT]: ...
    def distinct(self, *on: Col[Any] | Expr[Any]) -> Select[RetT]: ...
    def for_update(self, *, wait: RowLockWait = "wait") -> Select[RetT]: ...
    def for_share(self, *, wait: RowLockWait = "wait") -> Select[RetT]: ...
    def tag(self, op_tag: str) -> Select[RetT]: ...
    def timeout_ms(self, ms: int) -> Select[RetT]: ...
```

Immutable `SELECT` query builder. Every fluent method returns a new `Select` instance. Enforces FK join hygiene (`JoinLintError` on ambiguous or unindexed FKs unless `.allow_seq_scan(reason=...)` is declared).

---

## INSERT, UPDATE, DELETE & MERGE

### `insert` {#insert}

```python title="signature"
def insert[T: Table](table: type[T]) -> Insert[T]: ...
```

Starts a single-row `INSERT INTO <table>` builder.

### `Insert` {#Insert}

```python title="signature"
class Insert[T: Table](Executable[T]):
    def values(self, row: T | Create[T] | Mapping[str, PgValue]) -> Insert[T]: ...
    def from_select(
        self,
        columns: Sequence[Col[Any]],
        query: Select[Any],
    ) -> InsertFromSelect[T]: ...
    def on_conflict_do_nothing(self, *target: Col[Any]) -> Insert[T]: ...
    def on_conflict_do_update(
        self,
        *target: Col[Any],
        set_: Sequence[Assign],
        where: Expr[bool] | None = None,
    ) -> Insert[T]: ...
    def on_conflict_do_select(self, *target: Col[Any]) -> Insert[T]: ...
    def returning(self, *cols: ReturningRef | Col[Any]) -> Insert[Any]: ...
    def tag(self, op_tag: str) -> Insert[T]: ...
    def timeout_ms(self, ms: int) -> Insert[T]: ...
```

Single-row `INSERT` builder with `ON CONFLICT DO NOTHING / DO UPDATE / DO SELECT` and `RETURNING` support.

### `InsertFromSelect` {#InsertFromSelect}

```python title="signature"
class InsertFromSelect[T: Table](Executable[T]):
    def returning(self, *cols: ReturningRef | Col[Any]) -> InsertFromSelect[Any]: ...
    def tag(self, op_tag: str) -> InsertFromSelect[T]: ...
    def timeout_ms(self, ms: int) -> InsertFromSelect[T]: ...
```

`INSERT INTO <table> (...) SELECT ...` builder produced by `Insert.from_select(...)`.

### `insert_many` {#insert_many}

```python title="signature"
def insert_many[T: Table](table: type[T], rows: Sequence[T | Create[T]]) -> InsertMany[T]: ...
```

Starts a constant-shape bulk `INSERT` using PostgreSQL `UNNEST(...) WITH ORDINALITY ORDER BY u.ord` so any batch size shares one prepared statement. See [Bulk Insert & Upsert](../story/03_bulk_insert_and_upsert.md).

### `InsertMany` {#InsertMany}

```python title="signature"
class InsertMany[T: Table](Executable[T]):
    def on_conflict_do_nothing(self, *target: Col[Any]) -> InsertMany[T]: ...
    def on_conflict_do_update(
        self,
        *target: Col[Any],
        set_: Sequence[Assign],
        where: Expr[bool] | None = None,
    ) -> InsertMany[T]: ...
    def returning(self, *cols: ReturningRef | Col[Any]) -> InsertMany[Any]: ...
    def tag(self, op_tag: str) -> InsertMany[T]: ...
    def timeout_ms(self, ms: int) -> InsertMany[T]: ...
```

Bulk `UNNEST`-backed `INSERT` builder.

### `insert_subtype` {#insert_subtype}

```python title="signature"
def insert_subtype[T: Table](
    subtype: type[T],
    row: T | Create[T],
) -> InsertSubtype[T]: ...
```

Atomically inserts a Class-Table Inheritance (CTI) base row and subtype row in a single 1-RTT writable CTE. See [Inheritance, Payments & Tasks](../story/07_inheritance_payments_tasks.md).

### `InsertSubtype` {#InsertSubtype}

```python title="signature"
class InsertSubtype[T: Table](Executable[T]):
    def tag(self, op_tag: str) -> InsertSubtype[T]: ...
    def timeout_ms(self, ms: int) -> InsertSubtype[T]: ...
```

Executable 1-RTT CTI subtype insert statement returned by `insert_subtype(...)`.

### `update` {#update}

```python title="signature"
def update[T: Table](table: type[T]) -> Update[T]: ...
```

Starts an `UPDATE <table>` builder. Raises `UnsafeDmlError` on compile/execute if neither `.where(...)` nor `.allow_full_table(reason=...)` is called.

### `Update` {#Update}

```python title="signature"
class Update[T: Table](Executable[T]):
    def set(self, *assigns: Assign) -> Update[T]: ...
    def patch(self, dto: Patch[T]) -> Update[T]: ...
    def where(self, predicate: Expr[bool]) -> Update[T]: ...
    def from_(self, *tables: type[Table] | CteTarget) -> Update[T]: ...
    def allow_full_table(self, *, reason: str) -> Update[T]: ...
    def returning(self, *cols: ReturningRef | Col[Any]) -> Update[Any]: ...
    def tag(self, op_tag: str) -> Update[T]: ...
    def timeout_ms(self, ms: int) -> Update[T]: ...
```

Immutable `UPDATE` builder supporting `SET`, `Patch[T]`, `FROM`, and PostgreSQL 18+ `RETURNING OLD.* / NEW.*`.

### `Assign` {#Assign}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Assign:
    column: Col[Any]
    value: PgValue | Expr[Any] | Col[Any] | ParamRef | UnsetType
```

Column assignment pair produced by `Col.set(value)` and passed to `Update.set(...)` or `on_conflict_do_update(set_=...)`.

### `delete` {#delete}

```python title="signature"
def delete[T: Table](table: type[T]) -> Delete[T]: ...
```

Starts a `DELETE FROM <table>` builder. Raises `UnsafeDmlError` if neither `.where(...)` nor `.allow_full_table(reason=...)` is called.

### `Delete` {#Delete}

```python title="signature"
class Delete[T: Table](Executable[T]):
    def where(self, predicate: Expr[bool]) -> Delete[T]: ...
    def using(self, *tables: type[Table] | CteTarget) -> Delete[T]: ...
    def allow_full_table(self, *, reason: str) -> Delete[T]: ...
    def returning(self, *cols: ReturningRef | Col[Any]) -> Delete[Any]: ...
    def tag(self, op_tag: str) -> Delete[T]: ...
    def timeout_ms(self, ms: int) -> Delete[T]: ...
```

Immutable `DELETE` builder supporting `USING` and `RETURNING`.

### `merge` {#merge}

```python title="signature"
def merge[T: Table](target: type[T]) -> Merge[T]: ...
```

Starts a PostgreSQL 18+ `MERGE INTO <target>` builder. See [Staging & Merge Import](../story/13_staging_and_merge_import.md).

### `Merge` {#Merge}

```python title="signature"
class Merge[T: Table](Executable[T]):
    def using(
        self,
        source: type[Table] | Select[Any] | Sequence[Mapping[str, PgValue]],
        *,
        on: Expr[bool],
    ) -> Merge[T]: ...
    def when_matched_update(
        self,
        *assigns: Assign,
        and_: Expr[bool] | None = None,
    ) -> Merge[T]: ...
    def when_matched_delete(self, *, and_: Expr[bool] | None = None) -> Merge[T]: ...
    def when_not_matched_insert(
        self,
        *assigns: Assign,
        and_: Expr[bool] | None = None,
    ) -> Merge[T]: ...
    def returning(self, *cols: ReturningRef | Col[Any] | Expr[Any]) -> Merge[ResultRow]: ...
    def tag(self, op_tag: str) -> Merge[T]: ...
    def timeout_ms(self, ms: int) -> Merge[T]: ...
```

Immutable `MERGE` builder supporting table, `SELECT`, or `UNNEST` sources and `RETURNING merge_action(), ...`.

### `merge_action` {#merge_action}

```python title="signature"
def merge_action() -> Expr[str]: ...
```

Emits PostgreSQL's `merge_action()` expression inside `Merge.returning(...)` (`'INSERT'`, `'UPDATE'`, or `'DELETE'`).

---

## RETURNING & Conflict References

### `excluded` {#excluded}

```python title="signature"
def excluded[T](column: Col[T]) -> Expr[T]: ...
```

References `EXCLUDED.<column>` inside `Insert.on_conflict_do_update(...)` and `InsertMany.on_conflict_do_update(...)`.

### `old` {#old}

```python title="signature"
def old[T](column: Col[T]) -> ReturningRef: ...
```

References PostgreSQL 18+ `OLD.<column>` inside `Update.returning(...)`, `Delete.returning(...)`, or `Merge.returning(...)`. See [Patch & Returning](../story/02_patch_and_returning.md).

### `new` {#new}

```python title="signature"
def new[T](column: Col[T]) -> ReturningRef: ...
```

References PostgreSQL 18+ `NEW.<column>` inside `Insert.returning(...)`, `Update.returning(...)`, or `Merge.returning(...)`.

### `Returning` {#Returning}

```python title="signature"
class Returning: ...
```

Sentinel/type namespace representing `RETURNING` projections on DML statements.

### `ReturningRef` {#ReturningRef}

```python title="signature"
class ReturningRef: ...
```

Typed reference to a column, `old(col)`, `new(col)`, or expression returned by a DML `RETURNING` clause.

---

## CTEs, LATERAL, Set Operations & Subqueries

### `cte` {#cte}

```python title="signature"
def cte(
    name: str,
    query: Select[Any] | SetOp[Any] | Executable[Any],
    *,
    columns: Sequence[str] = (),
    materialized: bool | None = None,
) -> Cte | WriteCte: ...
```

Defines a named Common Table Expression (`WITH <name> AS [NOT] MATERIALIZED (...)`). Returns `WriteCte` when wrapping a DML statement (`Insert`/`Update`/`Delete`/`Merge`), or `Cte` for read queries.

### `recursive_cte` {#recursive_cte}

```python title="signature"
def recursive_cte(
    name: str,
    base: Select[Any],
    step: Callable[[CteRef], Select[Any]],
    *,
    union_all: bool = True,
    columns: Sequence[str] = (),
    search: tuple[Literal["depth", "breadth"], Sequence[str], str] | None = None,
    cycle: tuple[Sequence[str], str, str] | None = None,
) -> Cte: ...
```

Defines a `WITH RECURSIVE` CTE with optional SQL-standard `SEARCH DEPTH/BREADTH FIRST` and `CYCLE` detection clauses. See [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md).

### `Cte` {#Cte}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Cte:
    name: str
    columns: tuple[str, ...]
    recursive: bool
    materialized: bool | None
    base: Select[object] | SetOp[object]
```

Read-only CTE definition. Access columns via `my_cte.c.col_name` or `my_cte["col_name"]`.

### `WriteCte` {#WriteCte}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class WriteCte:
    name: str
    columns: tuple[str, ...]
    stmt: Executable[object]
```

Data-modifying CTE wrapping an `Insert`, `Update`, `Delete`, or `Merge` with `RETURNING`.

### `CteRef` {#CteRef}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CteRef:
    name: str
```

Self-reference handle passed into the `step` callback of `recursive_cte(...)`.

### `CteTarget` {#CteTarget}

```python title="signature"
class CteTarget(Protocol):
    @property
    def name(self) -> str: ...
```

Protocol satisfied by `Cte`, `WriteCte`, and `CteRef` when used as a `FROM` or `JOIN` target.

### `with_` {#with_}

```python title="signature"
def with_[RetT](
    first: Cte | WriteCte,
    *rest: Cte | WriteCte,
    query: Executable[RetT],
) -> WithQuery[RetT] | WriteWithQuery[RetT]: ...
```

Attaches one or more CTEs to a main query. Returns `WithQuery[RetT]` (a `ReadQuery`) when all CTEs and `query` are read-only, or `WriteWithQuery[RetT]` (an `Executable`) when any CTE or `query` writes.

### `WithQuery` {#WithQuery}

```python title="signature"
class WithQuery[RetT](ReadQuery[RetT]): ...
```

Read-only `WITH ... SELECT ...` query accepted by `Pool`, `ReadPool`, `Transaction`, and `ReadTransaction`.

### `WriteWithQuery` {#WriteWithQuery}

```python title="signature"
class WriteWithQuery[RetT](Executable[RetT]): ...
```

Data-modifying `WITH ...` query accepted by `Pool` and `Transaction` (statically rejected by `ReadPool` / `ReadTransaction`).

### `lateral` {#lateral}

```python title="signature"
def lateral(sub: Select[Any], *, alias: str) -> LateralSubquery: ...
```

Wraps a correlated `Select` as a `LATERAL (...) AS <alias>` join source.

### `LateralSubquery` {#LateralSubquery}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class LateralSubquery:
    sub: Select[object]
    alias: str
```

Correlated lateral subquery descriptor passed to `Select.join_lateral(...)`.

### `LateralJoinKind` {#LateralJoinKind}

```python title="signature"
type LateralJoinKind = Literal["inner", "left"]
```

Join kind for `Select.join_lateral(...)` (`INNER JOIN LATERAL` or `LEFT JOIN LATERAL ... ON TRUE`).

### `lateral_jsonb` {#lateral_jsonb}

```python title="signature"
def lateral_jsonb(
    expr: Expr[Any] | Col[Any],
    *,
    alias: str,
    columns: Sequence[tuple[str, str]],
) -> LateralJsonb: ...
```

Builds a `LATERAL jsonb_to_recordset(...) AS <alias>(...)` set-returning join source.

### `LateralJsonb` {#LateralJsonb}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class LateralJsonb:
    expr: Expr[Any] | Col[Any]
    alias: str
    columns: tuple[tuple[str, str], ...]
```

Descriptor for a `jsonb_to_recordset` lateral join.

### `JoinKind` {#JoinKind}

```python title="signature"
type JoinKind = Literal["inner", "left", "right", "full"]
```

Join type accepted by `Select.join(..., kind=...)`.

### `RowLockWait` {#RowLockWait}

```python title="signature"
type RowLockWait = Literal["wait", "nowait", "skip_locked"]
```

Row-level lock wait policy for `Select.for_update(wait=...)` and `Select.for_share(wait=...)`. See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md).

### `union` {#union}

```python title="signature"
def union[RetT](
    left: Select[RetT] | SetOp[RetT],
    right: Select[RetT] | SetOp[RetT],
) -> SetOp[RetT]: ...
```

Combines two compatible queries with `UNION` (deduplicating rows).

### `union_all` {#union_all}

```python title="signature"
def union_all[RetT](
    left: Select[RetT] | SetOp[RetT],
    right: Select[RetT] | SetOp[RetT],
) -> SetOp[RetT]: ...
```

Combines two compatible queries with `UNION ALL`.

### `intersect` {#intersect}

```python title="signature"
def intersect[RetT](
    left: Select[RetT] | SetOp[RetT],
    right: Select[RetT] | SetOp[RetT],
) -> SetOp[RetT]: ...
```

Combines two compatible queries with `INTERSECT`.

### `except_` {#except_}

```python title="signature"
def except_[RetT](
    left: Select[RetT] | SetOp[RetT],
    right: Select[RetT] | SetOp[RetT],
) -> SetOp[RetT]: ...
```

Combines two compatible queries with `EXCEPT`.

### `SetOp` {#SetOp}

```python title="signature"
class SetOp[RetT](ReadQuery[RetT]):
    def order_by(self, *specs: OrderSpec | Col[Any] | Expr[Any]) -> SetOp[RetT]: ...
    def limit(self, n: int) -> SetOp[RetT]: ...
    def offset(self, n: int) -> SetOp[RetT]: ...
```

Executable set-operation query (`UNION`, `UNION ALL`, `INTERSECT`, `EXCEPT`).

### `subquery` {#subquery}

```python title="signature"
def subquery(sub: Select[Any], *, pg_type: str | None = None) -> Expr[PgValue]: ...
```

Wraps a scalar `Select` as a parenthesized scalar subquery expression.

### `exists` {#exists}

```python title="signature"
def exists(sub: Select[Any]) -> Expr[bool]: ...
```

Emits `EXISTS (<subquery>)`.

### `not_exists` {#not_exists}

```python title="signature"
def not_exists(sub: Select[Any]) -> Expr[bool]: ...
```

Emits `NOT EXISTS (<subquery>)`.

### `in_subquery` {#in_subquery}

```python title="signature"
def in_subquery(lhs: Col[Any] | Expr[Any], sub: Select[Any]) -> Expr[bool]: ...
```

Emits `<lhs> IN (<subquery>)`.

### `not_in_subquery` {#not_in_subquery}

```python title="signature"
def not_in_subquery(lhs: Col[Any] | Expr[Any], sub: Select[Any]) -> Expr[bool]: ...
```

Emits `<lhs> NOT IN (<subquery>)`.

---

## Compilation, Preparation & Execution Contracts

### `compile` {#compile}

```python title="signature"
def compile(stmt: Executable[object]) -> CompiledQuery: ...
```

Compiles any `Executable` query or DML builder in Rust without a database connection and returns its canonical `CompiledQuery`.

### `CompiledQuery` {#CompiledQuery}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CompiledQuery:
    sql: str
    shape_hash: int
    param_types: tuple[str, ...]
    cacheable: bool
    requires_pg19: bool
    op_tag: str | None
```

Deterministic Rust compilation output containing canonical SQL, 64-bit `shape_hash`, PostgreSQL parameter type OIDs/names, and PG 19 capability flag.

### `prepare` {#prepare}

```python title="signature"
def prepare[RetT](
    stmt_or_fn: Executable[RetT] | Callable[..., Executable[RetT]],
) -> PreparedQuery[RetT]: ...
```

Pre-compiles a parameterized statement (using `param(...)` placeholders) once into a reusable `PreparedQuery[RetT]` (or `ReadPreparedQuery[RetT]`). See [Pipelining, Prepared & Streaming](../story/10_pipelining_prepared_stream.md).

### `PreparedQuery` {#PreparedQuery}

```python title="signature"
class PreparedQuery[RetT]:
    def bind(self, **values: PgValue) -> BoundQuery[RetT]: ...
```

Pre-compiled statement ready to bind named `param(...)` arguments without re-running Python AST construction.

### `ReadPreparedQuery` {#ReadPreparedQuery}

```python title="signature"
class ReadPreparedQuery[RetT](PreparedQuery[RetT]):
    def bind(self, **values: PgValue) -> ReadBoundQuery[RetT]: ...
```

Read-only specialization of `PreparedQuery[RetT]` whose `.bind(...)` returns a `ReadBoundQuery[RetT]`.

### `BoundQuery` {#BoundQuery}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class BoundQuery[RetT](Executable[RetT]): ...
```

Executable statement pairing a `PreparedQuery[RetT]` with concrete parameter bindings.

### `ReadBoundQuery` {#ReadBoundQuery}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ReadBoundQuery[RetT](ReadQuery[RetT]): ...
```

Read-only specialization of `BoundQuery[RetT]` accepted by `ReadPool` and `ReadTransaction`.

### `Executable` {#Executable}

```python title="signature"
class Executable[RetT]: ...
```

Base type for all executable statements (reads and writes) accepted by `Pool` and `Transaction`.

### `ReadQuery` {#ReadQuery}

```python title="signature"
class ReadQuery[RetT](Executable[RetT]): ...
```

Base type for read-only queries (`Select`, `SetOp`, `WithQuery`, `ReadBoundQuery`) accepted by `ReadPool` and `ReadTransaction`.

### `ResultRow` {#ResultRow}

```python title="signature"
class ResultRow:
    def __getitem__(self, key: int | str) -> PgValue: ...
    def __getattr__(self, name: str) -> PgValue: ...
```

Lightweight projected row returned by `.columns(...)`, `select_expr(...)`, and custom `RETURNING` projections. Supports both positional indexing and attribute/key access.

### `currval` {#currval}

```python title="signature"
def currval(column: Col[int]) -> CurrvalRef: ...
```

References PostgreSQL `currval(pg_get_serial_sequence(...))` for an identity/serial column within a pipelined transaction.

### `CurrvalRef` {#CurrvalRef}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CurrvalRef:
    table: type[Table]
    column: str
```

Descriptor returned by `currval(...)`.

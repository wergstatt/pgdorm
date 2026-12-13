# Queries & DML

`pgdorm` compiles typed Python query and DML builders into deterministic PostgreSQL and a `ShapeHash` in Rust — with zero raw SQL execution.

See [Patch & Returning](../story/02_patch_and_returning.md), [Bulk Insert & Upsert](../story/03_bulk_insert_and_upsert.md), [Joins & Folios](../story/05_joins_and_folios.md), [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md), and [Staging & Merge Import](../story/13_staging_and_merge_import.md).

---

## Agent Quick-Reference Cheat Sheet

| Need | Exact `pgdorm` API |
| :--- | :--- |
| **Select columns** | `pg.select(Table).columns(Table.a, Table.b)` returns typed `tuple[A, B]` (1–8 cols) or `ResultRow` (9+); add `.into(MyDataclass)` for named hydration. |
| **Filtering (`.where`)** | Single-argument boolean expression — combine predicates with `&` / `\|` (`.where((Table.a == 1) & (Table.b > 0))`, never `.where(a, b)`). |
| **Inserts** | `pg.insert(Table).values(Table(...))` — pass a model instance or `pg.Create[Table]` (not bare keyword arguments). |
| **Aggregates & SQL funcs** | Use built-ins `pg.count()`, `pg.sum(x)`, `pg.avg(x)`, `pg.min(x)`, `pg.max(x)` or `pg.func("date_trunc", "day", T.ts)`. |
| **Type casts** | `pg.cast(expr, "numeric")` or `expr.cast("text", returns=str)`. |
| **CTEs & joins** | `c = pg.cte("c", q)`, reference columns with `c.col("id")` (never `c.c.id` / `c["id"]`), run via `pg.with_(c, query=pg.select(c).columns(...))` or `.join_cte(c, on=...)`. |
| **Pagination** | Prefer keyset pagination; bounded offsets work directly via `.offset(n)` (optional `reason="..."`). |
| **`ltree` paths** | `col.ltree_ancestor_of(p)` (`@>`), `col.ltree_descendant_of(p)` (`<@`), `col.ltree_match(pat)` (`~`), `col.ltree_concat(p)` (`||`). |
| **Transactions & locks** | `async with pool.transaction() as tx:` auto-commits or rolls back on error; `await tx.execute(...) -> int`; `await tx.lock(T, mode=pg.enums.TableLockMode.SHARE_ROW_EXCLUSIVE, timeout="2s")`. |
| **1-RTT pipelines** | `async with pool.pipeline() as pipe: h = pipe.add(stmt)` then read `h.all()` / `h.one()` *after* the block exits. |
| **Arrow export** | `import pyarrow as pa; tbl = pa.table(await pool.arrow(query))`. |

---

## SELECT Builders

### `select` {#select}

<!-- dorm:sig pgdorm:select -->
```python title="signature"
@overload
def select[T: Table](table: type[T]) -> Select[T]: ...

@overload
def select[TT: TypeTable](table: type[TT]) -> Select[TT]: ...

@overload
def select(table: CteTarget | UnnestSource) -> Select[ResultRow]: ...
```

Used in: [Ch. 1 — First Check-In](../story/01_hello_dorm.md) · [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 4 — A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md) · [Ch. 5 — Group Bookings & Folios](../story/05_joins_and_folios.md) · +36 more
<!-- /dorm:sig -->

Starts a typed `SELECT` query targeting a `Table`, `TableAlias`, or `CteTarget`.

A joined-table subtype (`joined=True`) brings its ancestors along: `select(CleaningTask)` joins `task USING (task_id)`. An aliased subtype joins each ancestor as `<alias>__<ancestor>`, so `ct = CleaningTask.alias("ct")` reads `ct.summary` from `ct__task` and two aliases of one subtype never collide. `.join(...)`, `semi_join`/`anti_join` and `asof_join`/`knn_join` accept subtypes too. When the foreign key lives on an ancestor (`Room → CleaningTask` via `task.room_id`), that ancestor is joined first. An outer join then also matches the subtype's discriminator, so rows of other variants don't match.

### `select_expr` {#select_expr}

<!-- dorm:sig pgdorm:select_expr -->
```python title="signature"
@overload
def select_expr[T1: PgValue](first: ProjectableExpr[T1], /) -> Select[tuple[T1]]: ...

@overload
def select_expr(first: ExprBase | ColBase, *rest: ExprBase | ColBase) -> Select[ResultRow]: ...
```

Used in: [Ch. 21 — Views, Functions & Triggers](../story/21_programmable_postgres.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · +3 more
<!-- /dorm:sig -->

Starts a table-less `SELECT <expr>, ...` query (e.g., `select_expr(now())` or scalar function calls), returning `ResultRow` instances.

### `unnest` {#unnest}

<!-- dorm:sig pgdorm:unnest -->
```python title="signature"
def unnest(**cols: Sequence[PgValue]) -> UnnestSource: ...
```

Used in: [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)
<!-- /dorm:sig -->

Builds a typed inline `unnest($1::T[], ...) WITH ORDINALITY AS <alias>(..., ord)` relation (`UnnestSource`) for `SELECT`, `JOIN`, or `UPDATE ... FROM` with constant SQL shape regardless of batch size.

### `Select` {#Select}

<!-- dorm:sig pgdorm.typing:Select -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Select[RetT](SelectClausesMixin, ReadQuery[RetT]):
    @overload
    def columns[T1: PgValue](self, c1: ProjectableExpr[T1], /) -> Select[tuple[T1]]: ...
    @overload
    def columns[T1: PgValue, T2: PgValue](
        self, c1: ProjectableExpr[T1], c2: ProjectableExpr[T2], /
    ) -> Select[tuple[T1, T2]]: ...
    @overload
    def columns[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ProjectableExpr[T1], c2: ProjectableExpr[T2], c3: ProjectableExpr[T3], /
    ) -> Select[tuple[T1, T2, T3]]: ...
    @overload
    def columns[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ProjectableExpr[T1],
        c2: ProjectableExpr[T2],
        c3: ProjectableExpr[T3],
        c4: ProjectableExpr[T4],
        /,
    ) -> Select[tuple[T1, T2, T3, T4]]: ...
    @overload
    def columns[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ProjectableExpr[T1],
        c2: ProjectableExpr[T2],
        c3: ProjectableExpr[T3],
        c4: ProjectableExpr[T4],
        c5: ProjectableExpr[T5],
        /,
    ) -> Select[tuple[T1, T2, T3, T4, T5]]: ...
    @overload
    def columns[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ProjectableExpr[T1],
        c2: ProjectableExpr[T2],
        c3: ProjectableExpr[T3],
        c4: ProjectableExpr[T4],
        c5: ProjectableExpr[T5],
        c6: ProjectableExpr[T6],
        /,
    ) -> Select[tuple[T1, T2, T3, T4, T5, T6]]: ...
    @overload
    def columns[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ProjectableExpr[T1],
        c2: ProjectableExpr[T2],
        c3: ProjectableExpr[T3],
        c4: ProjectableExpr[T4],
        c5: ProjectableExpr[T5],
        c6: ProjectableExpr[T6],
        c7: ProjectableExpr[T7],
        /,
    ) -> Select[tuple[T1, T2, T3, T4, T5, T6, T7]]: ...
    @overload
    def columns[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
        T8: PgValue,
    ](
        self,
        c1: ProjectableExpr[T1],
        c2: ProjectableExpr[T2],
        c3: ProjectableExpr[T3],
        c4: ProjectableExpr[T4],
        c5: ProjectableExpr[T5],
        c6: ProjectableExpr[T6],
        c7: ProjectableExpr[T7],
        c8: ProjectableExpr[T8],
        /,
    ) -> Select[tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...
    @overload
    def columns(self, *items: ColBase | ExprBase) -> Select[ResultRow]: ...
    def select_except(self, *cols: ColBase) -> Select[ResultRow]: ...
    def into[M](self, model: type[M]) -> Select[M]: ...
    def join(
        self,
        target: AnyTable | UnnestSource,
        *,
        kind: JoinKind = JoinKind.INNER,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: Expr[bool] | None = None,
        require_using: bool = False,
    ) -> Self: ...
    def left_join(
        self,
        target: AnyTable | UnnestSource,
        *,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: Expr[bool] | None = None,
        require_using: bool = False,
    ) -> Self: ...
    def semi_join(
        self,
        target: AnyTable,
        *,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: Expr[bool] | None = None,
        where: Expr[bool] | None = None,
    ) -> Self: ...
    def anti_join(
        self,
        target: AnyTable,
        *,
        via: ColBase | tuple[ColBase, ...] | None = None,
        on: Expr[bool] | None = None,
        where: Expr[bool] | None = None,
    ) -> Self: ...
    def join_lateral(
        self,
        target: LateralSubquery,
        *,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
        on: Expr[bool] | None = None,
    ) -> Self: ...
    def include(
        self,
        child_table: AnyTable,
        *,
        alias: str | None = None,
        through: type[Table] | None = None,
        on: Expr[bool] | None = None,
        where: Expr[bool] | None = None,
        order_by: IncludeOrderBy = None,
        limit: int | None = None,
    ) -> Self: ...
    @overload
    def join_cte(
        self,
        target: CteTarget,
        left: CteJoinKey,
        right: CteJoinKey,
        *,
        kind: JoinKind = JoinKind.INNER,
    ) -> Self: ...
    @overload
    def join_cte(
        self,
        target: CteTarget,
        *,
        on: Sequence[tuple[CteJoinCol, CteJoinCol]],
        kind: JoinKind = JoinKind.INNER,
    ) -> Self: ...
    def distinct(self, *on: ColBase | ExprBase) -> Self: ...
    def group_by(self, *items: ColBase | ExprBase | GroupBySpec) -> Self: ...
    def having(self, predicate: Expr[bool]) -> Self: ...
    def qualify(self, predicate: Expr[bool]) -> Self: ...
    def allow_seq_scan(self, *, reason: str) -> Self: ...
    def offset(self, n: int, *, reason: str | None = None) -> Self: ...
    def seek_after(self, *cursor_vals: SeekCursorVal) -> Self: ...
    def seek_before(self, *cursor_vals: SeekCursorVal) -> Self: ...
    def asof_join(
        self,
        target: AnyTable,
        *,
        on_at: tuple[ColBase | ExprBase, ColBase],
        by: TemporalBy | None = None,
        via: ColBase | tuple[ColBase, ...] | None = None,
        direction: AsofDirection = AsofDirection.BACKWARD,
        tolerance: PgValue | None = None,
        where: Expr[bool] | None = None,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
    ) -> Self: ...
    def knn_join(
        self,
        target: AnyTable,
        *,
        on_at: tuple[ColBase | ExprBase, ColBase],
        k: int = 1,
        by: TemporalBy | None = None,
        via: ColBase | tuple[ColBase, ...] | None = None,
        max_distance: PgValue | None = None,
        where: Expr[bool] | None = None,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
    ) -> Self: ...
    def for_update(
        self, *, of: Sequence[type[Table]] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Self: ...
    def for_no_key_update(
        self, *, of: Sequence[type[Table]] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Self: ...
    def for_share(
        self, *, of: Sequence[type[Table]] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Self: ...
    def for_key_share(
        self, *, of: Sequence[type[Table]] = (), nowait: bool = False, skip_locked: bool = False
    ) -> Self: ...
    def where(self, *predicates: Expr[bool] | None) -> Self: ...
    def unfiltered(self, *, reason: str) -> Self: ...
    def order_by(self, *specs: OrderSpec | ColBase) -> Self: ...
    def limit(self, n: int) -> Self: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

Immutable `SELECT` query builder. Every fluent method returns a new `Select` instance. Enforces FK join hygiene (`JoinLintError` on ambiguous or unindexed FKs unless `.allow_seq_scan(reason=...)` is declared).

Use `.select_except(*cols)` on a `Table` or `TypeTable` query to project every column except the excluded ones in declaration order (returns `Select[ResultRow]`; raises `QueryBuildError` on non-column arguments, columns not belonging to the target table, non-table sources, or excluding every column).

Use `.into(Model)` to hydrate into any `@dataclass`, `NamedTuple`, or Pydantic `BaseModel` — including nested DTO containers and embedded `pg.Table` / `pg.TypeTable` fields (regular, STI polymorphic, CTI joined subtypes, and repeated `Table.alias(...)` roles) at any nesting depth. Outer-joined tables (`LEFT`/`RIGHT`/`FULL`, or inner joins chained after an outer join) must be annotated `T | None`; unreferenced bridge tables are omitted from `SELECT`. See [Cookbook · FastAPI Nested Endpoints](../cookbook/fastapi_nested_endpoints.md).

---

## INSERT, UPDATE, DELETE & MERGE

### `insert` {#insert}

<!-- dorm:sig pgdorm:insert -->
```python title="signature"
def insert[T: Table](table: type[T]) -> Insert[T]: ...
```

Used in: [Ch. 1 — First Check-In](../story/01_hello_dorm.md) · [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 4 — A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md) · +33 more
<!-- /dorm:sig -->

Starts a single-row `INSERT INTO <table>` builder.

### `Insert` {#Insert}

<!-- dorm:sig pgdorm.typing:Insert -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Insert[T: Table](_OnConflictMixin[T], Executable[T]):
    @overload
    def values(
        self,
        instance: T | Create[T],
        *,
        by_name: Literal[False] = False,
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...
    @overload
    def values(
        self,
        instance: object,
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...
    def from_select(
        self,
        query: InsertSourceQuery,
        columns: Sequence[ColBase] | None = None,
    ) -> InsertFromSelect[T]: ...
    def on_conflict_do_nothing(self, *target: ColBase) -> Self: ...
    def on_conflict_do_update(
        self,
        *target: ColBase,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        update_cols: Sequence[ColBase] | None = None,
        preserve: Sequence[ColBase] | None = None,
        assignments: Sequence[Assign] = (),
        where: Expr[bool] | None = None,
        **sets: UpdateValue | UnsetType,
    ) -> Self: ...
    def on_conflict_do_select(self, *target: ColBase, for_lock: RowLockMode | None = None) -> Self: ...
    @overload
    def returning(self, target: type[T], /) -> Returning[T]: ...
    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> Returning[tuple[T1]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Returning[tuple[T1, T2]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Returning[tuple[T1, T2, T3]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4]]: ...
    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase | ExprBase
    ) -> Returning[ResultRow]: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

Single-row `INSERT` builder with `ON CONFLICT DO NOTHING / DO UPDATE / DO SELECT` and `RETURNING` support.

### `InsertFromSelect` {#InsertFromSelect}

<!-- dorm:sig pgdorm.typing:InsertFromSelect -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class InsertFromSelect[T: Table](_OnConflictMixin[T], Executable[T]):
    def on_conflict_do_nothing(self, *target: ColBase) -> Self: ...
    def on_conflict_do_update(
        self,
        *target: ColBase,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        update_cols: Sequence[ColBase] | None = None,
        preserve: Sequence[ColBase] | None = None,
        assignments: Sequence[Assign] = (),
        where: Expr[bool] | None = None,
        **sets: UpdateValue | UnsetType,
    ) -> Self: ...
    def on_conflict_do_select(self, *target: ColBase, for_lock: RowLockMode | None = None) -> Self: ...
    @overload
    def returning(self, target: type[T], /) -> Returning[T]: ...
    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> Returning[tuple[T1]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Returning[tuple[T1, T2]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Returning[tuple[T1, T2, T3]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4]]: ...
    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase | ExprBase
    ) -> Returning[ResultRow]: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

`INSERT INTO <table> (...) SELECT ...` builder produced by `Insert.from_select(...)`.

### `insert_many` {#insert_many}

<!-- dorm:sig pgdorm:insert_many -->
```python title="signature"
@overload
def insert_many[T: Table](
    table: type[T], instances: Sequence[T], *, by_name: Literal[False] = False
) -> InsertMany[T]: ...

@overload
def insert_many[T: Table](
    table: type[T],
    instances: Sequence[object],
    *,
    by_name: Literal[True],
    exclude: Sequence[ColBase | str] = (),
) -> InsertMany[T]: ...
```

Used in: [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 4 — A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md) · [Ch. 5 — Group Bookings & Folios](../story/05_joins_and_folios.md) · [Ch. 6 — No Double Bookings](../story/06_temporal_bookings.md) · +19 more
<!-- /dorm:sig -->

Starts a constant-shape bulk `INSERT` using PostgreSQL `UNNEST(...) WITH ORDINALITY ORDER BY u.ord` so any batch size shares one prepared statement. See [Bulk Insert & Upsert](../story/03_bulk_insert_and_upsert.md).

### `InsertMany` {#InsertMany}

<!-- dorm:sig pgdorm.typing:InsertMany -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class InsertMany[T: Table](_OnConflictMixin[T], Executable[T]):
    def on_conflict_do_nothing(self, *target: ColBase) -> Self: ...
    def on_conflict_do_update(
        self,
        *target: ColBase,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        update_cols: Sequence[ColBase] | None = None,
        preserve: Sequence[ColBase] | None = None,
        assignments: Sequence[Assign] = (),
        where: Expr[bool] | None = None,
        **sets: UpdateValue | UnsetType,
    ) -> Self: ...
    def on_conflict_do_select(self, *target: ColBase, for_lock: RowLockMode | None = None) -> Self: ...
    @overload
    def returning(self, target: type[T], /) -> Returning[T]: ...
    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> Returning[tuple[T1]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Returning[tuple[T1, T2]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Returning[tuple[T1, T2, T3]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4]]: ...
    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase | ExprBase
    ) -> Returning[ResultRow]: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

Bulk `UNNEST`-backed `INSERT` builder.

### `insert_subtype` {#insert_subtype}

<!-- dorm:sig pgdorm:insert_subtype -->
```python title="signature"
def insert_subtype[T: Table](table: type[T], **values: PgValue | UnsetType) -> InsertSubtype[T]: ...
```

Used in: [Ch. 7 — Payments & Chores](../story/07_inheritance_payments_tasks.md)
<!-- /dorm:sig -->

Atomically inserts a Class-Table Inheritance (CTI) base row and subtype row in a single 1-RTT writable CTE. See [Inheritance, Payments & Tasks](../story/07_inheritance_payments_tasks.md).

### `InsertSubtype` {#InsertSubtype}

<!-- dorm:sig pgdorm.typing:InsertSubtype -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class InsertSubtype[T: Table](_ReturningMixin[T], Executable[T]):
    @overload
    def returning(self, target: type[T], /) -> Returning[T]: ...
    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> Returning[tuple[T1]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Returning[tuple[T1, T2]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Returning[tuple[T1, T2, T3]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4]]: ...
    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase | ExprBase
    ) -> Returning[ResultRow]: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

Executable 1-RTT CTI subtype insert statement returned by `insert_subtype(...)`.

### `update` {#update}

<!-- dorm:sig pgdorm:update -->
```python title="signature"
def update[T: Table](table: type[T]) -> Update[T]: ...
```

Used in: [Ch. 1 — First Check-In](../story/01_hello_dorm.md) · [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 6 — No Double Bookings](../story/06_temporal_bookings.md) · +15 more
<!-- /dorm:sig -->

Starts an `UPDATE <table>` builder. Raises `UnsafeDmlError` on compile/execute if neither `.where(...)` nor `.allow_full_table(reason=...)` is called.

On a joined-table subtype, the ancestors join in as `FROM task WHERE task.task_id = cleaning_task.task_id`, so filters and `RETURNING` can use inherited columns. `SET` must still name the subtype's own columns; update inherited columns through `pg.update(Task)`.

### `Update` {#Update}

<!-- dorm:sig pgdorm.typing:Update -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Update[T: Table](_FilteredDmlMixin[T], Executable[T]):
    def from_(self, *sources: type[Table] | CteTarget) -> Update[T]: ...
    def set(self, *assignments: Assign, **values: UpdateValue | UnsetType) -> Update[T]: ...
    def patch(self, patch: Patch[T]) -> Update[T]: ...
    def allow_full_table(self, *, reason: str) -> Self: ...
    def where(self, *predicates: Expr[bool] | None) -> Self: ...
    def unfiltered(self, *, reason: str) -> Self: ...
    @overload
    def returning(self, target: type[T], /) -> Returning[T]: ...
    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> Returning[tuple[T1]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Returning[tuple[T1, T2]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Returning[tuple[T1, T2, T3]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4]]: ...
    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase | ExprBase
    ) -> Returning[ResultRow]: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

Immutable `UPDATE` builder supporting `SET`, `Patch[T]`, `FROM`, and `RETURNING OLD.* / NEW.*`.

### `Assign` {#Assign}

<!-- dorm:sig pgdorm:Assign -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Assign:
    column: ColBase
    value: PgValue | ExprBase | ColBase | ParamRefBase | UnsetType
```

Used in: [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md)
<!-- /dorm:sig -->

Column assignment pair constructed with `pg.Assign(column=..., value=...)` and passed to `Update.set(...)` or `Insert.on_conflict_do_update(assignments=(...))`.

### `delete` {#delete}

<!-- dorm:sig pgdorm:delete -->
```python title="signature"
def delete[T: Table](table: type[T]) -> Delete[T]: ...
```

Used in: [Ch. 1 — First Check-In](../story/01_hello_dorm.md) · [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 7 — Payments & Chores](../story/07_inheritance_payments_tasks.md) · [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · +5 more
<!-- /dorm:sig -->

Starts a `DELETE FROM <table>` builder. Raises `UnsafeDmlError` if neither `.where(...)` nor `.allow_full_table(reason=...)` is called.

Deleting a joined-table subtype deletes its root row (`DELETE FROM task USING cleaning_task ...`). `ON DELETE CASCADE` then removes every subtype level, so no `task` row is left claiming to be a cleaning task.

### `Delete` {#Delete}

<!-- dorm:sig pgdorm.typing:Delete -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Delete[T: Table](_FilteredDmlMixin[T], Executable[T]):
    def using(self, *sources: type[Table] | CteTarget) -> Delete[T]: ...
    def allow_full_table(self, *, reason: str) -> Self: ...
    def where(self, *predicates: Expr[bool] | None) -> Self: ...
    def unfiltered(self, *, reason: str) -> Self: ...
    @overload
    def returning(self, target: type[T], /) -> Returning[T]: ...
    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> Returning[tuple[T1]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Returning[tuple[T1, T2]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Returning[tuple[T1, T2, T3]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4]]: ...
    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase | ExprBase
    ) -> Returning[ResultRow]: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

Immutable `DELETE` builder supporting `USING` and `RETURNING`.

### `merge` {#merge}

<!-- dorm:sig pgdorm:merge -->
```python title="signature"
def merge[T: Table](target: type[T]) -> Merge[T, Table]: ...
```

Used in: [Ch. 13 — The Nightly Feed](../story/13_staging_and_merge_import.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Starts a `MERGE INTO <target>` builder. See [Staging & Merge Import](../story/13_staging_and_merge_import.md).

### `Merge` {#Merge}

<!-- dorm:sig pgdorm.typing:Merge -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Merge[TargetT: Table, SourceT: Table](
    _FilterableReturningMixin[TargetT], Executable[TargetT]
):
    @overload
    def using[S: Table](self, source: type[S]) -> Merge[TargetT, S]: ...
    @overload
    def using(self, source: Select[QueryRow]) -> Merge[TargetT, Table]: ...
    def using_rows[S: Table](self, rows: Sequence[S]) -> Merge[TargetT, S]: ...
    def on(self, *keys: ColBase | tuple[ColBase, ColBase]) -> Merge[TargetT, SourceT]: ...
    def when_matched_update(
        self,
        *assignments: Assign,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        **sets: MergeAssignValue,
    ) -> Merge[TargetT, SourceT]: ...
    def when_matched_delete(self) -> Merge[TargetT, SourceT]: ...
    def when_not_matched_insert(
        self,
        *assignments: Assign,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        **cols: MergeAssignValue,
    ) -> Merge[TargetT, SourceT]: ...
    def when_not_matched_do_nothing(self) -> Merge[TargetT, SourceT]: ...
    def unfiltered(self, *, reason: str) -> Self: ...
    @overload
    def returning(self, target: type[T], /) -> Returning[T]: ...
    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> Returning[tuple[T1]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Returning[tuple[T1, T2]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Returning[tuple[T1, T2, T3]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4]]: ...
    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase | ExprBase
    ) -> Returning[ResultRow]: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

Immutable `MERGE` builder supporting table, `SELECT`, or `UNNEST` sources and `RETURNING merge_action(), ...`.

### `merge_action` {#merge_action}

<!-- dorm:sig pgdorm:merge_action -->
```python title="signature"
def merge_action() -> ReturningRef[str]: ...
```

Used in: [Ch. 13 — The Nightly Feed](../story/13_staging_and_merge_import.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md)
<!-- /dorm:sig -->

Emits PostgreSQL's `merge_action()` expression inside `Merge.returning(...)` (`'INSERT'`, `'UPDATE'`, or `'DELETE'`).

---

## RETURNING & Conflict References

### `excluded` {#excluded}

<!-- dorm:sig pgdorm:excluded -->
```python title="signature"
@overload
def excluded[T: PgValue](col: Col[T]) -> Expr[T]: ...

@overload
def excluded(col: ColBase) -> Expr[PgValue]: ...
```

Used in: [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md)
<!-- /dorm:sig -->

References `EXCLUDED.<column>` inside `Insert.on_conflict_do_update(...)` and `InsertMany.on_conflict_do_update(...)`.

### `old` {#old}

<!-- dorm:sig pgdorm:old -->
```python title="signature"
def old[T: PgValue](col: Col[T]) -> ReturningRef[T]: ...
```

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 13 — The Nightly Feed](../story/13_staging_and_merge_import.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [1 · Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)
<!-- /dorm:sig -->

References `OLD.<column>` inside `Update.returning(...)`, `Delete.returning(...)`, or `Merge.returning(...)`. See [Patch & Returning](../story/02_patch_and_returning.md).

### `new` {#new}

<!-- dorm:sig pgdorm:new -->
```python title="signature"
def new[T: PgValue](col: Col[T]) -> ReturningRef[T]: ...
```

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 13 — The Nightly Feed](../story/13_staging_and_merge_import.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [1 · Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)
<!-- /dorm:sig -->

References `NEW.<column>` inside `Insert.returning(...)`, `Update.returning(...)`, or `Merge.returning(...)`.

### `Returning` {#Returning}

<!-- dorm:sig pgdorm.typing:Returning -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Returning[RetT](_TimeoutMixin, Executable[RetT]):
    def into[M](self, model: type[M]) -> Returning[M]: ...
    def tag(self, op_name: str) -> Returning[RetT]: ...
    def allow_unprobeable(self, *, reason: str) -> Returning[RetT]: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

Sentinel/type namespace representing `RETURNING` projections on DML statements (`INSERT`, `UPDATE`, `DELETE`, `MERGE`). Call `.into(Model)` to hydrate returned rows into a `@dataclass`, `NamedTuple`, or Pydantic `BaseModel`: `.returning(Table).into(Model)` validates fields against `Table` and automatically narrows `RETURNING` to the DTO's declared columns (or expands embedded `Table` fields), while `.returning(col1, col2).into(Model)` hydrates explicit columns/expressions by name.

### `ReturningRef` {#ReturningRef}

<!-- dorm:sig pgdorm.typing:ReturningRef -->
```python title="signature"
class ReturningRef[T = PgValue](ReturningRefBase): ...
```
<!-- /dorm:sig -->

Typed reference to a column, `old(col)`, `new(col)`, or expression returned by a DML `RETURNING` clause.

---

## CTEs, LATERAL, Set Operations & Subqueries

### `cte` {#cte}

<!-- dorm:sig pgdorm:cte -->
```python title="signature"
@overload
def cte(
    name: str,
    query: ReadQuery[object],
    *,
    materialized: bool | None = None,
    columns: Sequence[str] = (),
) -> Cte: ...

@overload
def cte(
    name: str,
    query: Executable[object],
    *,
    materialized: bool | None = None,
    columns: Sequence[str] = (),
) -> WriteCte: ...
```

Used in: [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md) · [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Defines a named Common Table Expression (`WITH <name> AS [NOT] MATERIALIZED (...)`). Returns `WriteCte` when wrapping a DML statement (`Insert`/`Update`/`Delete`/`Merge`), or `Cte` for read queries.

### `recursive_cte` {#recursive_cte}

<!-- dorm:sig pgdorm:recursive_cte -->
```python title="signature"
def recursive_cte(
    name: str,
    base: Select[object],
    step: Callable[[CteRef], Select[object]],
    *,
    union_all: bool = True,
    columns: Sequence[str] = (),
    search: tuple[SearchOrder, Sequence[str], str] | None = None,
    cycle: tuple[Sequence[str], str, str] | None = None,
) -> Cte: ...
```

Used in: [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md)
<!-- /dorm:sig -->

Defines a `WITH RECURSIVE` CTE with optional SQL-standard `SEARCH DEPTH/BREADTH FIRST` and `CYCLE` detection clauses. See [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md).

### `Cte` {#Cte}

<!-- dorm:sig pgdorm.typing:Cte -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Cte(_CteColMixin):
    name: str
    columns: tuple[str, ...] = ()
    recursive: bool = False
    materialized: bool | None = None
    base: Select[object] | SetOpBase
    recursive_step: tuple[bool, Select[object]] | None = None
    search: tuple[SearchOrder, tuple[str, ...], str] | None = None
    cycle: tuple[tuple[str, ...], str, str] | None = None
```
<!-- /dorm:sig -->

Read-only CTE definition. Access columns via `my_cte.col("col_name")`. Pass the CTE to `pg.with_(my_cte, query=...)` and specify explicit `.columns(...)` when selecting from it (`pg.select(my_cte).columns(my_cte.col("col_name"))`).

### `WriteCte` {#WriteCte}

<!-- dorm:sig pgdorm.typing:WriteCte -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class WriteCte(_CteColMixin):
    name: str
    columns: tuple[str, ...] = ()
    materialized: bool | None = None
    base: Executable[object]
```
<!-- /dorm:sig -->

Data-modifying CTE wrapping an `Insert`, `Update`, `Delete`, or `Merge` with `RETURNING`.

### `CteRef` {#CteRef}

<!-- dorm:sig pgdorm.typing:CteRef -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CteRef(_CteColMixin):
    name: str
```
<!-- /dorm:sig -->

Self-reference handle passed into the `step` callback of `recursive_cte(...)`.

### `CteTarget` {#CteTarget}

<!-- dorm:sig pgdorm.typing:CteTarget -->
```python title="signature"
class CteTarget(Protocol):
    @property
    def __pg_is_cte__(self) -> bool: ...
    @property
    def name(self) -> str: ...
    def col(self, col_name: str) -> Expr: ...
```
<!-- /dorm:sig -->

Protocol satisfied by `Cte`, `WriteCte`, and `CteRef` when used as a `FROM` or `JOIN` target.

### `with_` {#with_}

<!-- dorm:sig pgdorm:with_ -->
```python title="signature"
@overload
def with_[RetT](first: Cte, *rest: Cte, query: Select[RetT] | SetOp[RetT]) -> WithQuery[RetT]: ...

@overload
def with_[RetT](
    first: Cte | WriteCte, *rest: Cte | WriteCte, query: Executable[RetT]
) -> WriteWithQuery[RetT]: ...
```

Used in: [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md) · [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Attaches one or more CTEs to a main query. Returns `WithQuery[RetT]` (a `ReadQuery`) when all CTEs and `query` are read-only, or `WriteWithQuery[RetT]` (an `Executable`) when any CTE or `query` writes.

### `WithQuery` {#WithQuery}

<!-- dorm:sig pgdorm.typing:WithQuery -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class WithQuery[RetT = ResultRow](_TaggableMixin, ReadQuery[RetT]):
    def into[M](self, model: type[M]) -> WithQuery[M]: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

Read-only `WITH ... SELECT ...` query accepted by `Pool`, `ReadPool`, `Transaction`, and `ReadTransaction`.

### `WriteWithQuery` {#WriteWithQuery}

<!-- dorm:sig pgdorm.typing:WriteWithQuery -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class WriteWithQuery[RetT = ResultRow](_TaggableMixin, Executable[RetT]):
    def into[M](self, model: type[M]) -> WriteWithQuery[M]: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

Data-modifying `WITH ...` query accepted by `Pool` and `Transaction` (statically rejected by `ReadPool` / `ReadTransaction`).

### `lateral` {#lateral}

<!-- dorm:sig pgdorm:lateral -->
```python title="signature"
def lateral(subquery: SelectSubquery, *, alias: str) -> LateralSubquery: ...
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Wraps a correlated `Select` as a `LATERAL (...) AS <alias>` join source.

### `LateralSubquery` {#LateralSubquery}

<!-- dorm:sig pgdorm.typing:LateralSubquery -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class LateralSubquery:
    subquery: SelectSubquery
    alias: str
```
<!-- /dorm:sig -->

Correlated lateral subquery descriptor passed to `Select.join_lateral(...)`.

### `LateralJoinKind` {#LateralJoinKind}

<!-- dorm:sig pgdorm.typing:LateralJoinKind -->
```python title="signature"
class LateralJoinKind(StrEnum):
    INNER = "inner"
    LEFT = "left"
    CROSS = "cross"
```
<!-- /dorm:sig -->

Join kind for `Select.join_lateral(...)` (`JOIN LATERAL` or `LEFT JOIN LATERAL ... ON TRUE`).

### `lateral_json` {#lateral_json}

<!-- dorm:sig pgdorm:lateral_json -->
```python title="signature"
def lateral_json(
    parent: type[Table],
    child: type[Table],
    *,
    on: tuple[ColBase, ColBase],
    fields: Sequence[ColBase | tuple[str, str]],
    alias: str,
    parent_cols: Sequence[ColBase] | None = None,
    child_order_by: Sequence[OrderSpec] = (),
) -> LateralJsonb: ...
```

Used in: [Ch. 9 — The Endless Guest List](../story/09_keyset_pagination_plans.md)
<!-- /dorm:sig -->

Builds a 1-query `LEFT JOIN LATERAL` plain JSON array load (`coalesce(json_agg(json_build_object(...)), '[]'::json)`), avoiding PostgreSQL binary `JSONB` tree construction and key sorting when streaming API responses.

### `lateral_jsonb` {#lateral_jsonb}

<!-- dorm:sig pgdorm:lateral_jsonb -->
```python title="signature"
def lateral_jsonb(
    parent: type[Table],
    child: type[Table],
    *,
    on: tuple[ColBase, ColBase],
    fields: Sequence[ColBase | tuple[str, str]],
    alias: str,
    parent_cols: Sequence[ColBase] | None = None,
    child_order_by: Sequence[OrderSpec] = (),
) -> LateralJsonb: ...
```

Used in: [Ch. 9 — The Endless Guest List](../story/09_keyset_pagination_plans.md)
<!-- /dorm:sig -->

Builds a `LATERAL jsonb_to_recordset(...) AS <alias>(...)` set-returning join source.

### `LateralJsonb` {#LateralJsonb}

<!-- dorm:sig pgdorm.typing:LateralJsonb -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class LateralJsonb(_WhereOrderLimitMixin, ReadQuery[ResultRow]):
    def where(self, *predicates: Expr[bool] | None) -> Self: ...
    def unfiltered(self, *, reason: str) -> Self: ...
    def order_by(self, *specs: OrderSpec | ColBase) -> Self: ...
    def limit(self, n: int) -> Self: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

Descriptor for a `jsonb_to_recordset` lateral join.

### `JoinKind` {#JoinKind}

<!-- dorm:sig pgdorm.typing:JoinKind -->
```python title="signature"
class JoinKind(StrEnum):
    INNER = "inner"
    LEFT = "left"
    RIGHT = "right"
    FULL = "full"
    CROSS = "cross"
```
<!-- /dorm:sig -->

Join type accepted by `Select.join(..., kind=...)`.

### `RowLockWait` {#RowLockWait}

<!-- dorm:sig pgdorm.typing:RowLockWait -->
```python title="signature"
class RowLockWait(StrEnum):
    WAIT = "wait"
    NOWAIT = "nowait"
    SKIP_LOCKED = "skip_locked"
```
<!-- /dorm:sig -->

Row-level lock wait policy used by `Select.for_update(nowait=..., skip_locked=...)` and `Select.for_share(nowait=..., skip_locked=...)`. See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md).

### `union` {#union}

<!-- dorm:sig pgdorm:union -->
```python title="signature"
def union[RetT](left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Combines two compatible queries with `UNION` (deduplicating rows).

### `union_all` {#union_all}

<!-- dorm:sig pgdorm:union_all -->
```python title="signature"
def union_all[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]: ...
```

Used in: [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md)
<!-- /dorm:sig -->

Combines two compatible queries with `UNION ALL`.

### `intersect` {#intersect}

<!-- dorm:sig pgdorm:intersect -->
```python title="signature"
def intersect[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Combines two compatible queries with `INTERSECT`.

### `except_` {#except_}

<!-- dorm:sig pgdorm:except_ -->
```python title="signature"
def except_[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]: ...
```

Used in: [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md)
<!-- /dorm:sig -->

Combines two compatible queries with `EXCEPT`.

### `SetOp` {#SetOp}

<!-- dorm:sig pgdorm.typing:SetOp -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SetOp[RetT = ResultRow](SetOpBase, ReadQuery[RetT]):
    def into[M](self, model: type[M]) -> SetOp[M]: ...
    def union(self, other: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]: ...
    def union_all(self, other: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]: ...
    def intersect(self, other: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]: ...
    def except_(self, other: Select[RetT] | SetOp[RetT]) -> SetOp[RetT]: ...
```
<!-- /dorm:sig -->

Executable set-operation query (`UNION`, `UNION ALL`, `INTERSECT`, `EXCEPT`).

### `subquery` {#subquery}

<!-- dorm:sig pgdorm:subquery -->
```python title="signature"
def subquery[RetT](sub: Select[RetT], *, pg_type: str | None = None) -> Expr[PgValue]: ...
```
<!-- /dorm:sig -->

Wraps a scalar `Select` as a parenthesized scalar subquery expression.

### `exists` {#exists}

<!-- dorm:sig pgdorm:exists -->
```python title="signature"
def exists[RetT](sub: Select[RetT]) -> Expr[bool]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `EXISTS (<subquery>)`.

### `not_exists` {#not_exists}

<!-- dorm:sig pgdorm:not_exists -->
```python title="signature"
def not_exists[RetT](sub: Select[RetT]) -> Expr[bool]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `NOT EXISTS (<subquery>)`.

### `in_subquery` {#in_subquery}

<!-- dorm:sig pgdorm:in_subquery -->
```python title="signature"
def in_subquery[RetT](lhs: ColBase | ExprBase, sub: Select[RetT]) -> Expr[bool]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `<lhs> IN (<subquery>)`.

### `not_in_subquery` {#not_in_subquery}

<!-- dorm:sig pgdorm:not_in_subquery -->
```python title="signature"
def not_in_subquery[RetT](lhs: ColBase | ExprBase, sub: Select[RetT]) -> Expr[bool]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Emits `<lhs> NOT IN (<subquery>)`.

---

## Compilation, Preparation & Execution Contracts

### `compile` {#compile}

<!-- dorm:sig pgdorm:compile -->
```python title="signature"
def compile(
    stmt: Executable[object],
    *,
    search_path: str | None = None,
) -> CompiledQuery: ...
```

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 5 — Group Bookings & Folios](../story/05_joins_and_folios.md) · [Ch. 9 — The Endless Guest List](../story/09_keyset_pagination_plans.md) · +3 more
<!-- /dorm:sig -->

Compiles any `Executable` query or DML builder in Rust without a database connection and returns its canonical `CompiledQuery`.

### `inspect_coverage` {#inspect_coverage}

<!-- dorm:sig pgdorm:inspect_coverage -->
```python title="signature"
def inspect_coverage(
    stmt: Executable[object] | PreparedQuery[object],
    *,
    search_path: str | None = None,
) -> SqlQueryCoverage: ...
```

Used in: [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Statically inspects an `Executable` or `PreparedQuery` without touching PostgreSQL, returning its `SqlQueryCoverage` branch plan, shadow `probe_sql`, `probe_timing`, `unprobeable_reason`, and any `.allow_unprobeable(reason=...)` acknowledgement (`unprobeable_ack_reason`). Uses the 562 `pg_proc`-verified PostgreSQL built-in catalog plus registered `@pg.function` metadata to distinguish probeable queries from volatile/side-effecting statements before tests even connect to PostgreSQL.

Every query and DML builder (`Select`, `Insert`, `InsertMany`, `InsertFromSelect`, `InsertSubtype`, `Update`, `Delete`, `Merge`, `Returning`, `SetOp`, `WithQuery`) also exposes `.allow_unprobeable(reason="...")` to explicitly acknowledge statements that cannot be shadow-probed (such as `SKIP LOCKED`, writable CTEs, or volatile functions) when enforcing `--pgdorm-sql-cov-fail-on-unprobeable` / `--fail-on-unprobeable`. See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

### `CompiledQuery` {#CompiledQuery}

<!-- dorm:sig pgdorm.typing:CompiledQuery -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CompiledQuery:
    sql: str
    shape_hash: int
    param_types: tuple[str, ...]
    cacheable: bool
    requires_pg19: bool
    op_tag: str | None = None
```
<!-- /dorm:sig -->

Deterministic Rust compilation output containing canonical SQL, 64-bit `shape_hash`, PostgreSQL parameter type OIDs/names, and newer-server capability flag.

### `prepare` {#prepare}

<!-- dorm:sig pgdorm:prepare -->
```python title="signature"
@overload
def prepare[RetT](
    stmt_or_fn: ReadQuery[RetT] | Callable[..., ReadQuery[RetT]],
) -> ReadPreparedQuery[RetT]: ...

@overload
def prepare[RetT](
    stmt_or_fn: Executable[RetT] | Callable[..., Executable[RetT]],
) -> PreparedQuery[RetT]: ...
```

Used in: [Ch. 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md) · [Prepared Queries](../guide/prepared-queries.md)
<!-- /dorm:sig -->

Pre-compiles a parameterized statement (using `param(...)` placeholders) once into a reusable `PreparedQuery[RetT]` (or `ReadPreparedQuery[RetT]`). See the [Prepared Queries Guide](../guide/prepared-queries.md) and [Chapter 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md).

### `PreparedQuery` {#PreparedQuery}

<!-- dorm:sig pgdorm.typing:PreparedQuery -->
```python title="signature"
class PreparedQuery[RetT]:
    @property
    def param_names(self) -> tuple[str, ...]: ...
    @property
    def sql(self) -> str: ...
    def bind(self, *args: PgValue, **kwargs: PgValue) -> BoundQuery[RetT]: ...
```
<!-- /dorm:sig -->

Pre-compiled statement ready to bind named `param(...)` arguments without re-running Python AST construction.

### `ReadPreparedQuery` {#ReadPreparedQuery}

<!-- dorm:sig pgdorm.typing:ReadPreparedQuery -->
```python title="signature"
class ReadPreparedQuery[RetT](PreparedQuery[RetT]):
    def bind(self, *args: PgValue, **kwargs: PgValue) -> ReadBoundQuery[RetT]: ...
```
<!-- /dorm:sig -->

Read-only specialization of `PreparedQuery[RetT]` whose `.bind(...)` returns a `ReadBoundQuery[RetT]`.

### `BoundQuery` {#BoundQuery}

<!-- dorm:sig pgdorm.typing:BoundQuery -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class BoundQuery[RetT](Executable[RetT]): ...
```
<!-- /dorm:sig -->

Executable statement pairing a `PreparedQuery[RetT]` with concrete parameter bindings.

### `ReadBoundQuery` {#ReadBoundQuery}

<!-- dorm:sig pgdorm.typing:ReadBoundQuery -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ReadBoundQuery[RetT](BoundQuery[RetT], ReadQuery[RetT]): ...
```
<!-- /dorm:sig -->

Read-only specialization of `BoundQuery[RetT]` accepted by `ReadPool` and `ReadTransaction`.

### `Executable` {#Executable}

<!-- dorm:sig pgdorm:Executable -->
```python title="signature"
class Executable[RetT]:
    def pipe[R](self, fn: Callable[[Self], R]) -> R: ...
    def apply_if[V, R](self, val: V | None, fn: Callable[[Self, V], R]) -> Self | R: ...
    def when[R](self, cond: bool, fn: Callable[[Self], R]) -> Self | R: ...
```
<!-- /dorm:sig -->

Base type for all executable statements (reads and writes) accepted by `Pool` and `Transaction`.

### `ReadQuery` {#ReadQuery}

<!-- dorm:sig pgdorm.typing:ReadQuery -->
```python title="signature"
class ReadQuery[RetT](Executable[RetT]): ...
```
<!-- /dorm:sig -->

Base type for read-only queries (`Select`, `SetOp`, `WithQuery`, `ReadBoundQuery`) accepted by `ReadPool` and `ReadTransaction`.

### `ResultRow` {#ResultRow}

<!-- dorm:sig pgdorm:ResultRow -->
```python title="signature"
type ResultRow = tuple[PgValue, ...]
```

Used in: [6 · Search, JSONPath & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Lightweight projected row returned by `.columns(...)`, `select_expr(...)`, and custom `RETURNING` projections. Supports both positional indexing and attribute/key access.

### `currval` {#currval}

<!-- dorm:sig pgdorm:currval -->
```python title="signature"
def currval(col: Col[int]) -> int: ...
```

Used in: [Ch. 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md) · [Prepared Queries](../guide/prepared-queries.md) · [1 · Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)
<!-- /dorm:sig -->

References PostgreSQL `currval(pg_get_serial_sequence(...))` for an identity/serial column within a pipelined transaction.

### `CurrvalRef` {#CurrvalRef}

<!-- dorm:sig pgdorm.typing:CurrvalRef -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CurrvalRef:
    table: TableRef
    column: str
```
<!-- /dorm:sig -->

Descriptor returned by `currval(...)`.

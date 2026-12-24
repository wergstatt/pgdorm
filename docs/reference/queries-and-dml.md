# Queries & DML

`pgdorm` compiles typed Python query and DML builders into deterministic PostgreSQL and a `ShapeHash` in Rust — with zero raw SQL execution.

See [Patch & Returning](../story/02_patch_and_returning.md), [Bulk Insert & Upsert](../story/03_bulk_insert_and_upsert.md), [Joins & Folios](../story/05_joins_and_folios.md), [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md), and [Staging & Merge Import](../story/13_staging_and_merge_import.md).

---

## SELECT Builders

### `select` {#select}

<!-- dorm:sig pgdorm:select -->
```python title="signature"
@overload
def select[T: Table | TypeTable](table: type[T]) -> Select[T]: ...

@overload
def select(table: CteTarget | UnnestSource) -> Select[ResultRow]: ...
```

Used in: [Ch. 1 — First Check-In](../story/01_hello_dorm.md) · [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 4 — A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md) · [Ch. 5 — Group Bookings & Folios](../story/05_joins_and_folios.md) · +37 more
<!-- /dorm:sig -->

Starts a typed `SELECT` query targeting a `Table`, `TableAlias`, or `CteTarget`.

### `select_expr` {#select_expr}

<!-- dorm:sig pgdorm:select_expr -->
```python title="signature"
@overload
def select_expr[T1: PgValue](first: ProjectableExpr[T1], /) -> Select[tuple[T1]]: ...

@overload
def select_expr(first: ExprBase | ColBase, *rest: ExprBase | ColBase) -> Select[ResultRow]: ...
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Starts a table-less `SELECT <expr>, ...` query (e.g., `select_expr(now())` or scalar function calls), returning `ResultRow` instances.

### `unnest` {#unnest}

<!-- dorm:sig pgdorm:unnest -->
```python title="signature"
def unnest(**cols: Sequence[PgValue]) -> UnnestSource: ...
```

Used in: [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md)
<!-- /dorm:sig -->

Builds a typed inline `unnest($1::T[], ...) WITH ORDINALITY AS <alias>(..., ord)` relation (`UnnestSource`) for `SELECT`, `JOIN`, or `UPDATE ... FROM` with constant SQL shape regardless of batch size.

### `Select` {#Select}

<!-- dorm:sig pgdorm.typing:Select -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Select(SelectClausesMixin, _SetOpChainMixin, ReadQuery[_RetT_co]):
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
        target: AnyTable | UnnestSource | CteTarget,
        *,
        kind: JoinKind = JoinKind.INNER,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        require_using: bool = False,
    ) -> Self: ...
    def left_join(
        self,
        target: AnyTable | UnnestSource | CteTarget,
        *,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        require_using: bool = False,
    ) -> Self: ...
    def semi_join(
        self,
        target: AnyTable,
        *,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
    ) -> Self: ...
    def anti_join(
        self,
        target: AnyTable,
        *,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
    ) -> Self: ...
    def every_join(
        self,
        target: AnyTable,
        *,
        where: BoolPredicate,
        via: ColBase | Sequence[ColBase] | None = None,
        on: BoolPredicate | None = None,
        require_non_empty: bool = False,
    ) -> Self: ...
    def join_lateral(
        self,
        target: LateralSubquery,
        *,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
        on: BoolPredicate | None = None,
    ) -> Self: ...
    def include(
        self,
        child_table: AnyTable,
        *,
        alias: str | None = None,
        through: type[Table] | None = None,
        on: BoolPredicate | None = None,
        where: BoolPredicate | None = None,
        order_by: IncludeOrderBy = None,
        limit: int | None = None,
    ) -> Self: ...
    @overload
    def join_cte(
        self,
        target: CteTarget,
        *,
        on: BoolPredicate | Sequence[tuple[CteJoinCol, CteJoinCol]],
        kind: JoinKind = JoinKind.INNER,
    ) -> Self: ...
    @overload
    def join_cte(
        self,
        target: CteTarget,
        *,
        kind: Literal[JoinKind.CROSS],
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
    def distinct(self, *on: ColBase | ExprBase) -> Self: ...
    def group_by(self, *items: ColBase | ExprBase | GroupBySpec) -> Self: ...
    def having(self, *predicates: BoolPredicate | None) -> Self: ...
    def allow_seq_scan(self, *, reason: str) -> Self: ...
    def offset(self, n: int, *, reason: str | None = None) -> Self: ...
    def seek_after(
        self, *cursor_vals: SeekCursorVal, allow_non_unique_reason: str | None = None
    ) -> Self: ...
    def seek_before(
        self, *cursor_vals: SeekCursorVal, allow_non_unique_reason: str | None = None
    ) -> Self: ...
    def asof_join(
        self,
        target: AnyTable,
        *,
        on_at: tuple[ColBase | ExprBase, ColBase],
        by: TemporalBy | None = None,
        via: ColBase | Sequence[ColBase] | None = None,
        direction: AsofDirection = AsofDirection.BACKWARD,
        tolerance: PgValue | None = None,
        where: BoolPredicate | None = None,
        kind: LateralJoinKind = LateralJoinKind.LEFT,
    ) -> Self: ...
    def knn_join(
        self,
        target: AnyTable,
        *,
        on_at: tuple[ColBase | ExprBase, ColBase],
        k: int = 1,
        by: TemporalBy | None = None,
        via: ColBase | Sequence[ColBase] | None = None,
        max_distance: PgValue | None = None,
        where: BoolPredicate | None = None,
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
    def where(self, *predicates: BoolPredicate | None) -> Self: ...
    def unfiltered(self, *, reason: str) -> Self: ...
    def order_by(self, *specs: OrderSpec | ColBase | ExprBase) -> Self: ...
    def limit(self, n: int) -> Self: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
    def union[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]: ...
    def union_all[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]: ...
    def intersect[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]: ...
    def intersect_all[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]: ...
    def except_[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]: ...
    def except_all[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]: ...
```

Used in: [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md)
<!-- /dorm:sig -->

Immutable `SELECT` query builder. Every fluent method returns a new `Select` instance. Enforces FK join hygiene (`JoinLintError` on ambiguous or unindexed FKs unless `.allow_seq_scan(reason=...)` is declared).

Use `.select_except(*cols)` on a `Table` or `TypeTable` query to project every column except the excluded ones in declaration order (returns `Select[ResultRow]`; raises `QueryBuildError` on non-column arguments, columns not belonging to the target table, non-table sources, or excluding every column).

Use `.into(Model)` to hydrate into any `@dataclass`, `NamedTuple`, or Pydantic `BaseModel` — including nested DTO containers and embedded `pgd.Table` / `pgd.TypeTable` fields (regular, STI polymorphic, and repeated `Table.alias(...)` roles) at any nesting depth. Outer-joined tables (`LEFT`/`RIGHT`/`FULL`, or inner joins chained after an outer join) must be annotated `T | None`; unreferenced bridge tables are omitted from `SELECT`. See [Cookbook · FastAPI Nested Endpoints](../cookbook/fastapi_nested_endpoints.md).

---

## INSERT, UPDATE, DELETE & MERGE

### `insert` {#insert}

<!-- dorm:sig pgdorm:insert -->
```python title="signature"
def insert[T: Table](target: type[T] | T | Create[T]) -> Insert[T]: ...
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
        /,
        *,
        by_name: Literal[False] = False,
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...
    @overload
    def values(
        self,
        instance: object,
        /,
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
        **overrides: InsertOverrideValue,
    ) -> Insert[T]: ...
    @overload
    def values(
        self,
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
        assignments: Assign[T] | Sequence[Assign[T]] = (),
        where: BoolPredicate | None = None,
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
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6]]: ...
    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7]]: ...
    @overload
    def returning[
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
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        c8: ReturningExpr[T8],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...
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
        assignments: Assign[T] | Sequence[Assign[T]] = (),
        where: BoolPredicate | None = None,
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
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6]]: ...
    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7]]: ...
    @overload
    def returning[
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
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        c8: ReturningExpr[T8],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...
    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase | ExprBase
    ) -> Returning[ResultRow]: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```

Used in: [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md)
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

Used in: [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 4 — A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md) · [Ch. 5 — Group Bookings & Folios](../story/05_joins_and_folios.md) · [Ch. 6 — No Double Bookings](../story/06_temporal_bookings.md) · +23 more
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
        assignments: Assign[T] | Sequence[Assign[T]] = (),
        where: BoolPredicate | None = None,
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
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6]]: ...
    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7]]: ...
    @overload
    def returning[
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
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        c8: ReturningExpr[T8],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...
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

### `update` {#update}

<!-- dorm:sig pgdorm:update -->
```python title="signature"
def update[T: Table](target: type[T] | Patch[T]) -> Update[T]: ...
```

Used in: [Ch. 1 — First Check-In](../story/01_hello_dorm.md) · [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 6 — No Double Bookings](../story/06_temporal_bookings.md) · +17 more
<!-- /dorm:sig -->

Starts an `UPDATE <table>` builder. Raises `UnsafeDmlError` on compile/execute if neither `.where(...)` nor `.allow_full_table(reason=...)` is called.

### `update_many` {#update_many}

<!-- dorm:sig pgdorm:update_many -->
```python title="signature"
@overload
def update_many[T: Table](
    table: type[T],
    rows: Sequence[T],
    *,
    fields: Sequence[ColBase],
    key: ColBase | Sequence[ColBase] | None = None,
    by_name: Literal[False] = False,
) -> Update[T]: ...

@overload
def update_many[T: Table](
    table: type[T],
    rows: Sequence[object],
    *,
    fields: Sequence[ColBase],
    key: ColBase | Sequence[ColBase] | None = None,
    by_name: Literal[True],
) -> Update[T]: ...
```

Used in: [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)
<!-- /dorm:sig -->

Builds a constant-shape bulk `UPDATE <table> SET ... FROM unnest($1::..., ...) AS _u(...) WHERE ...` statement from a sequence of row dicts or models, keeping SQL shape hash and prepared-statement cache usage O(1) regardless of batch size.

### `Update` {#Update}

<!-- dorm:sig pgdorm.typing:Update -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Update[T: Table](_FilteredDmlMixin[T], Executable[T]):
    def from_(self, *sources: AnyTable | CteTarget | UnnestSource) -> Update[T]: ...
    def set(self, *assignments: Assign[T], **values: UpdateValue | UnsetType) -> Update[T]: ...
    def patch(self, patch: Patch[T]) -> Update[T]: ...
    def where(self, *predicates: BoolPredicate | None) -> Self: ...
    def allow_full_table(self, *, reason: str) -> Self: ...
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
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6]]: ...
    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7]]: ...
    @overload
    def returning[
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
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        c8: ReturningExpr[T8],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...
    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase | ExprBase
    ) -> Returning[ResultRow]: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Immutable `UPDATE` builder supporting `SET`, `Patch[T]`, `FROM` (tables, `Table.alias(...)` self-joins, and CTEs), and `RETURNING OLD.* / NEW.*`.

### `Assign` {#Assign}

<!-- dorm:sig pgdorm.typing:Assign -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Assign[OwnerT = Never]:
    column: ColBase
    value: PgValue | ExprBase | ColBase | ParamRefBase | UnsetType
```

Used in: [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md)
<!-- /dorm:sig -->

Column assignment pair constructed with `pgt.Assign(column=..., value=...)` and passed to `Update.set(...)` or `Insert.on_conflict_do_update(assignments=(...))`.

### `delete` {#delete}

<!-- dorm:sig pgdorm:delete -->
```python title="signature"
def delete[T: Table](table: type[T]) -> Delete[T]: ...
```

Used in: [Ch. 1 — First Check-In](../story/01_hello_dorm.md) · [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 7 — Payments & Chores](../story/07_inheritance_payments_tasks.md) · [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · +5 more
<!-- /dorm:sig -->

Starts a `DELETE FROM <table>` builder. Raises `UnsafeDmlError` if neither `.where(...)` nor `.allow_full_table(reason=...)` is called.

### `truncate` {#truncate}

<!-- dorm:sig pgdorm:truncate -->
```python title="signature"
def truncate[T: Table](table: type[T]) -> Truncate[T]: ...
```

Used in: [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md)
<!-- /dorm:sig -->

Builds a `TRUNCATE <table>` statement strictly restricted to temporary (`temp=pgd.enums.OnCommit.*`, `pg_temp`) tables. Refuses permanent tables at compile time with `QueryBuildError`. See [Graph Topology & Paths](../cookbook/graph-topology-and-paths.md).

### `Delete` {#Delete}

<!-- dorm:sig pgdorm.typing:Delete -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Delete[T: Table](_FilteredDmlMixin[T], Executable[T]):
    def using(self, *sources: AnyTable | CteTarget | UnnestSource) -> Delete[T]: ...
    def where(self, *predicates: BoolPredicate | None) -> Self: ...
    def allow_full_table(self, *, reason: str) -> Self: ...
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
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6]]: ...
    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7]]: ...
    @overload
    def returning[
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
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        c8: ReturningExpr[T8],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...
    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase | ExprBase
    ) -> Returning[ResultRow]: ...
    def tag(self, op_name: str) -> Self: ...
    def allow_unprobeable(self, *, reason: str) -> Self: ...
    def timeout(self, duration: float | timedelta) -> Self: ...
```
<!-- /dorm:sig -->

Immutable `DELETE` builder supporting `USING` (tables, `Table.alias(...)` self-joins, and CTEs) and `RETURNING`.

### `merge` {#merge}

<!-- dorm:sig pgdorm:merge -->
```python title="signature"
def merge[T: Table](target: type[T]) -> Merge[T, Table]: ...
```

Used in: [Ch. 13 — The Nightly Feed](../story/13_staging_and_merge_import.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md) · +1 more
<!-- /dorm:sig -->

Starts a `MERGE INTO <target>` builder. See [Staging & Merge Import](../story/13_staging_and_merge_import.md).

### `Merge` {#Merge}

<!-- dorm:sig pgdorm.typing:Merge -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Merge[TargetT: Table, SourceT: Table](_AllowFullTableMixin[TargetT], Executable[TargetT]):
    def using[S: Table = Table](
        self, source: type[S] | Select[QueryRow] | CteTarget
    ) -> Merge[TargetT, S]: ...
    def using_rows[S: Table](self, rows: Sequence[S]) -> Merge[TargetT, S]: ...
    def on(
        self, *keys: ColBase | tuple[ColBase, ColBase | NamedExprBase]
    ) -> Merge[TargetT, SourceT]: ...
    def on_never(self) -> Merge[TargetT, SourceT]: ...
    def when_matched_update(
        self,
        *assignments: Assign[TargetT],
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        where: BoolPredicate | None = None,
        **sets: MergeAssignValue,
    ) -> Merge[TargetT, SourceT]: ...
    def when_matched_delete(self, where: BoolPredicate | None = None) -> Merge[TargetT, SourceT]: ...
    def when_matched_do_nothing(
        self, where: BoolPredicate | None = None
    ) -> Merge[TargetT, SourceT]: ...
    def when_not_matched_insert(
        self,
        *assignments: Assign[TargetT],
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
        where: BoolPredicate | None = None,
        **cols: MergeAssignValue,
    ) -> Merge[TargetT, SourceT]: ...
    def when_not_matched_do_nothing(
        self, where: BoolPredicate | None = None
    ) -> Merge[TargetT, SourceT]: ...
    def when_not_matched_by_source_delete(
        self, where: BoolPredicate | None = None
    ) -> Merge[TargetT, SourceT]: ...
    def when_not_matched_by_source_update(
        self,
        *assignments: Assign[TargetT],
        where: BoolPredicate | None = None,
        **sets: MergeAssignValue,
    ) -> Merge[TargetT, SourceT]: ...
    def when_not_matched_by_source_do_nothing(
        self, where: BoolPredicate | None = None
    ) -> Merge[TargetT, SourceT]: ...
    def allow_full_table(self, *, reason: str) -> Self: ...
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
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5]]: ...
    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6]]: ...
    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7]]: ...
    @overload
    def returning[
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
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        c8: ReturningExpr[T8],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...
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
def excluded[T](col: Col[T]) -> Expr[T]: ...
```

Used in: [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md)
<!-- /dorm:sig -->

References `EXCLUDED.<column>` inside `Insert.on_conflict_do_update(...)` and `InsertMany.on_conflict_do_update(...)`.

### `old` {#old}

<!-- dorm:sig pgdorm:old -->
```python title="signature"
def old[T: PgValue](col: Col[T]) -> ReturningRef[T]: ...
```

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 13 — The Nightly Feed](../story/13_staging_and_merge_import.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)
<!-- /dorm:sig -->

References `OLD.<column>` inside `Update.returning(...)`, `Delete.returning(...)`, or `Merge.returning(...)`. See [Patch & Returning](../story/02_patch_and_returning.md).

### `new` {#new}

<!-- dorm:sig pgdorm:new -->
```python title="signature"
def new[T: PgValue](col: Col[T]) -> ReturningRef[T]: ...
```

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 13 — The Nightly Feed](../story/13_staging_and_merge_import.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)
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
class ReturningRef[T = PgValue](ReturningRefBase):
    def alias(self, name: str) -> ReturningRef[T]: ...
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

Used in: [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · +2 more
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
    search: SearchClause | None = None,
    cycle: CycleClause | None = None,
) -> Cte: ...
```

Used in: [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md)
<!-- /dorm:sig -->

Defines a `WITH RECURSIVE` CTE with optional SQL-standard `SEARCH DEPTH/BREADTH FIRST` (`SearchClause`) and `CYCLE` (`CycleClause`) detection clauses. See [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md).

### `SearchClause` {#SearchClause}

<!-- dorm:sig pgdorm:SearchClause -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SearchClause:
    order: SearchOrder
    by: CteKeyArg | Sequence[CteKeyArg]
    set_col: str
```

Used in: [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md)
<!-- /dorm:sig -->

Typed `SEARCH DEPTH/BREADTH FIRST BY <cols> SET <set_col>` clause passed to `pgd.recursive_cte(..., search=pgd.SearchClause(...))`. See [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md).

### `CycleClause` {#CycleClause}

<!-- dorm:sig pgdorm:CycleClause -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CycleClause:
    columns: CteKeyArg | Sequence[CteKeyArg]
    set_col: str = "is_cycle"
    using_col: str = "path"
```

Used in: [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md)
<!-- /dorm:sig -->

Typed `CYCLE <cols> SET <set_col> USING <using_col>` cycle-detection clause passed to `pgd.recursive_cte(..., cycle=pgd.CycleClause(...))`. See [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md).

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
    search: SearchClause | None = None
    cycle: CycleClause | None = None
```
<!-- /dorm:sig -->

Read-only CTE definition. Access projected columns via typed subscript handles (`my_cte[Table.col]` or `my_cte[aliased_expr]`), and recursive metadata via `.search_col`, `.cycle_flag`, and `.cycle_path`. Pass the CTE to `pgd.with_(my_cte, query=...)` and specify explicit `.columns(...)` when selecting from it (`pgd.select(my_cte).columns(my_cte[Table.col])`).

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
    def name(self) -> str: ...
    def __getitem__[T](self, key: Col[T] | NamedExpr[T]) -> NamedExpr[T]: ...
    def col[R: PgValue](self, col_name: str, py_type: type[R]) -> NamedExpr[R]: ...
```
<!-- /dorm:sig -->

Protocol satisfied by `Cte`, `WriteCte`, and `CteRef` when used as a `FROM` or `JOIN` target.

### `KeyedFixpointPlan` {#KeyedFixpointPlan}

<!-- dorm:sig pgdorm.typing:KeyedFixpointPlan -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class KeyedFixpointPlan[T: Table]:
    state_table: type[T]
    ddl: tuple[RustCompiledQuery, ...]
    reset_stmt: Executable[object] | None
    seed_stmt: Executable[object] | None
    step_stmts: tuple[Executable[object], ...]
    tracked_indices: tuple[int, ...]
```
<!-- /dorm:sig -->

Compiled pure-SQL plan executed by [`Transaction.iterate_keyed(...)`](runtime-and-pool.md#Transaction) for `USING KEY` fixpoint recursion over a keyed `pg_temp` state table (`temp=pgd.enums.OnCommit.DROP` + `pgd.pk()`). Bundles temp-table DDL, optional reset/seed statements, and per-round DML statements whose `rows_affected` sum (`tracked_indices`) drives convergence until `0`. Declare `state_table` with `temp=pgd.enums.OnCommit.DROP` for PgBouncer `PoolMode.TRANSACTION` compatibility. See [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md).

### `KeyedSeed` {#KeyedSeed}

<!-- dorm:sig pgdorm.typing:KeyedSeed -->
```python title="signature"
type KeyedSeed = Select[object] | SetOpBase | WithQuery[object] | Executable[object]
```
<!-- /dorm:sig -->

Seed statement union accepted by `Transaction.iterate_keyed(..., seed=...)`. Read queries (`Select`, `SetOp`, `WithQuery`) are automatically wrapped in `INSERT INTO <state_table> SELECT ...`; DML `Executable` values (such as `pgd.insert_many(state_table, ...)`) must target `state_table`. Pass `seed=None` to continue from rows already staged in `state_table`.

### `KeyedStepInput` {#KeyedStepInput}

<!-- dorm:sig pgdorm.typing:KeyedStepInput -->
```python title="signature"
type KeyedStepInput[T: Table] = Callable[[type[T]], KeyedStepResult] | KeyedStepResult
```
<!-- /dorm:sig -->

Per-round step input accepted by `Transaction.iterate_keyed(..., step=...)`: a DML `Executable`, a non-empty sequence of `Executable` statements, or a callable `state_table -> Executable | Sequence[Executable]` containing at least one DML statement targeting `state_table` so convergence can be detected via `rows_affected == 0`.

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

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · +2 more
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

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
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

Correlated lateral subquery descriptor passed to `Select.join_lateral(...)`. Reference its projected columns via typed subscript handles (`lat[Table.col]` or `lat[aliased_expr]`).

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

Used in: [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md)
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

### `intersect_all` {#intersect_all}

<!-- dorm:sig pgdorm:intersect_all -->
```python title="signature"
def intersect_all[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Combines two compatible queries with `INTERSECT ALL` (preserving duplicate multiplicity). Also available fluently as `Select.intersect_all(other)`.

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

### `except_all` {#except_all}

<!-- dorm:sig pgdorm:except_all -->
```python title="signature"
def except_all[RetT](
    left: Select[RetT] | SetOp[RetT], right: Select[RetT] | SetOp[RetT]
) -> SetOp[RetT]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Combines two compatible queries with `EXCEPT ALL` (preserving duplicate multiplicity). Also available fluently as `Select.except_all(other)`.

### `SetOp` {#SetOp}

<!-- dorm:sig pgdorm.typing:SetOp -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SetOp[RetT = ResultRow](SetOpBase, _SetOpChainMixin, ReadQuery[RetT]):
    def into[M](self, model: type[M]) -> SetOp[M]: ...
    def union[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]: ...
    def union_all[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]: ...
    def intersect[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]: ...
    def intersect_all[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]: ...
    def except_[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]: ...
    def except_all[R](self: Select[R] | SetOp[R], other: Select[R] | SetOp[R]) -> SetOp[R]: ...
```

Used in: [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md)
<!-- /dorm:sig -->

Executable set-operation query (`UNION`, `UNION ALL`, `INTERSECT`, `EXCEPT`).

### `subquery` {#subquery}

<!-- dorm:sig pgdorm:subquery -->
```python title="signature"
def subquery[T: PgValue](sub: Select[tuple[T]], *, pg_type: str | None = None) -> Expr[T | None]: ...
```

Used in: [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md)
<!-- /dorm:sig -->

Wraps a scalar `Select` as a parenthesized scalar subquery expression.

### `exists` {#exists}

<!-- dorm:sig pgdorm:exists -->
```python title="signature"
def exists[RetT](sub: Select[RetT]) -> Expr[bool]: ...
```

Used in: [Ch. 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md) · [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Emits `EXISTS (<subquery>)`.

### `not_exists` {#not_exists}

<!-- dorm:sig pgdorm:not_exists -->
```python title="signature"
def not_exists[RetT](sub: Select[RetT]) -> Expr[bool]: ...
```

Used in: [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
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

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 5 — Group Bookings & Folios](../story/05_joins_and_folios.md) · [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md) · +2 more
<!-- /dorm:sig -->

Compiles any `Executable` query or DML builder in Rust without a database connection and returns its canonical `CompiledQuery`.

### `inspect_coverage` {#inspect_coverage}

<!-- dorm:sig pgdorm.testing:inspect_coverage -->
```python title="signature"
def inspect_coverage(
    stmt: Executable[object] | PreparedQuery[object],
    *,
    search_path: str | None = None,
    safe_functions: Sequence[str] = (),
    strict: bool = False,
) -> SqlQueryCoverage: ...
```

Used in: [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Statically inspects an `Executable` or `PreparedQuery` without touching PostgreSQL, returning its `SqlQueryCoverage` branch plan, shadow `probe_sql`, `probe_timing`, `unprobeable_reason`, and any `.allow_unprobeable(reason=...)` acknowledgement (`unprobeable_ack_reason`). Uses the 562 `pg_proc`-verified PostgreSQL built-in catalog to distinguish probeable queries from volatile/side-effecting statements before tests even connect to PostgreSQL.

Every query and DML builder (`Select`, `Insert`, `InsertMany`, `InsertFromSelect`, `Update`, `Delete`, `Merge`, `Returning`, `SetOp`, `WithQuery`) also exposes `.allow_unprobeable(reason="...")` to explicitly acknowledge statements that cannot be shadow-probed (such as `SKIP LOCKED`, writable CTEs, or volatile functions) when enforcing `--pgdorm-sql-cov-fail-on-unprobeable` / `--fail-on-unprobeable`. See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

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
    params: tuple[PgValue, ...] = ()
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

Used in: [Ch. 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md) · [Prepared Queries](../guide/prepared-queries.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md)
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

<!-- dorm:sig pgdorm.typing:Executable -->
```python title="signature"
class Executable(Generic[_RetT_co]):
    def pipe[R](self, fn: Callable[[Self], R]) -> R: ...
    def apply_if[V, R](self, val: V | None, fn: Callable[[Self, V], R]) -> Self | R: ...
    def when[R](self, cond: bool, fn: Callable[[Self], R]) -> Self | R: ...
    def fold[V](self, items: Iterable[V], fn: Callable[[Self, V], Self]) -> Self: ...
```

Used in: [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md)
<!-- /dorm:sig -->

Base type for all executable statements (reads and writes) accepted by `Pool` and `Transaction`.

### `ReadQuery` {#ReadQuery}

<!-- dorm:sig pgdorm.typing:ReadQuery -->
```python title="signature"
class ReadQuery(Executable[_RetT_co]): ...
```
<!-- /dorm:sig -->

Base type for read-only queries (`Select`, `SetOp`, `WithQuery`, `ReadBoundQuery`) accepted by `ReadPool` and `ReadTransaction`.

### `ResultRow` {#ResultRow}

<!-- dorm:sig pgdorm.typing:ResultRow -->
```python title="signature"
type ResultRow = tuple[PgValue, ...]
```

Used in: [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Lightweight projected row returned by `.columns(...)`, `select_expr(...)`, and custom `RETURNING` projections. Supports both positional indexing and attribute/key access.

### `currval` {#currval}

<!-- dorm:sig pgdorm:currval -->
```python title="signature"
def currval(col: Col[int]) -> int: ...
```

Used in: [Ch. 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · [Prepared Queries](../guide/prepared-queries.md) · [Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)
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

### `select_from_func` {#select_from_func}

<!-- dorm:sig pgdorm:select_from_func -->
```python title="signature"
def select_from_func(func_expr: ExprBase, *, alias: str = "f") -> FuncSelect[ResultRow]: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Builds a `FuncSelect` reading rows from a PostgreSQL set-returning function (`SELECT ... FROM <func>(...) AS <alias>`), supporting `.col()`, `.columns()`, `.where()`, `.order_by()`, `.limit()`, and `.into(...)`. See [Extensions, Typed JSONB & Temporal Constraints](../guide/extensions-and-jsonb.md).

### `FuncSelect` {#FuncSelect}

<!-- dorm:sig pgdorm.typing:FuncSelect -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class FuncSelect(Select[_RetT_co]):
    def col[R: PgValue](self, col_name: str, py_type: type[R]) -> NamedExpr[R]: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Typed `Select` builder targeting a PostgreSQL set-returning function created by `pgd.select_from_func(...)`, exposing `.col(name, py_type)` to reference projected function output columns.

# Models & Types

`pgdorm` models are slot-backed Python classes (`__slots__`, zero `__dict__`) that compile directly to PostgreSQL DDL and typed IR specs.

See [Hello Dorm](../story/01_hello_dorm.md), [Column Types & DDL](../story/04_column_types_and_ddl.md), [Temporal Bookings](../story/06_temporal_bookings.md), [Inheritance, Payments & Tasks](../story/07_inheritance_payments_tasks.md), and [Partitioning Door Events](../story/15_partitioning_door_events.md).

---

## Tables & Columns

### `AnyTable` {#AnyTable}

<!-- dorm:sig pgdorm:AnyTable -->
```python title="signature"
type AnyTable = type[Table | TypeTable]
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · +11 more
<!-- /dorm:sig -->

Union alias (`type[Table] | type[TypeTable]`) accepted by schema, DDL, and read-query APIs (`create_all`, `drop_all`, `to_svg_erd`, `Registry`, `select`, `join`, `plan_migration`).

### `Table` {#Table}

<!-- dorm:sig pgdorm:Table -->
```python title="signature"
class Table(metaclass=TableMeta):
    @property
    def xmin(self) -> int | None: ...
    @classmethod
    def alias(cls, name: str) -> TableAlias: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · +12 more
<!-- /dorm:sig -->

Base class for all `pgdorm` entity tables. Derives the PostgreSQL table name strictly in singular `snake_case` from the class name (explicit `name="..."` overrides raise `SchemaLintError`). Enforces own-PK hygiene (`<table_name>_id`), disjoint `TypeTable` naming, and `__slots__` layout. Supports class keyword options such as `schema=`, `temp=pgd.enums.OnCommit.*`, `abstract=`, `read_only=`, `unlogged=`, `variant=` (for single-table inheritance), and `comment=` (emitting PostgreSQL `COMMENT ON TABLE`, propagated through IR, DDL, ERD tooltips, and declarative migrations; empty strings and NUL bytes raise `SchemaLintError`).

### `TypeTable` {#TypeTable}

<!-- dorm:sig pgdorm:TypeTable -->
```python title="signature"
class TypeTable(IntEnum, metaclass=TypeTableMeta): ...
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · [Dormitory Schema (Full Example)](dormitory-schema.md) · +2 more
<!-- /dorm:sig -->

Base class for lookup / enum-backed reference tables. Subclass names must end with `Type` (`_type`), use an `int4` primary key, and declare a unique `code` column. Supports `comment=` for `COMMENT ON TABLE` metadata (empty strings and NUL bytes raise `SchemaLintError`). Raises `SchemaLintError` on naming or `IntEnum` mapping collisions. See [Type Tables & Enums](../story/field_notes_type_tables_and_enums.md).

### `Col` {#Col}

<!-- dorm:sig pgdorm:Col -->
```python title="signature"
class Col[T](ColBase[T]):
    def alias(self, name: str) -> AliasedExpr[T]: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · +12 more
<!-- /dorm:sig -->

Typed column descriptor bound to a `Table` class attribute. Accessing `MyTable.column_name` returns a `Col[T]` that supports typed comparison, arithmetic, ordering (`.asc()`, `.desc()`), and full-text operators; accessing the same attribute on an instance returns the hydrated Python value `T`.

### `col` {#col}

<!-- dorm:sig pgdorm:col -->
```python title="signature"
def col(
    *,
    default: object = UNSET,
    default_factory: Callable[[], object] | None = None,
    unique: bool | UniqueNulls = False,
    index: bool = False,
    server_managed: bool = False,
    immutable: bool = False,
    secret: bool = False,
    comment: str | None = None,
) -> _FieldReturn: ...
```

Used in: [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · +14 more
<!-- /dorm:sig -->

Declares column metadata on a `Table` field: uniqueness (`unique`), server-populated values (`server_managed`), write-once immutability (`immutable=True`, allowed on `INSERT`, rejected on `UPDATE`/`Patch`, and auto-skipped on `by_name=True` upserts), redaction in `repr`/logs (`secret`), literal/server-side/client-side defaults, and PostgreSQL column descriptions via `comment=` (also supported across `fk`, `logical_fk`, `self_fk`, `public_id`, `partition_key`, `generated`, `created_at`, `updated_at`, `discriminator`, and `jsonb`; empty strings and NUL bytes raise `SchemaLintError`).

### `pk` {#pk}

<!-- dorm:sig pgdorm:pk -->
```python title="signature"
def pk(*, comment: str | None = None) -> _FieldReturn: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · +12 more
<!-- /dorm:sig -->

Marks a field as the table's primary key (`<table_name>_id`). Permanent `pgd.Table` primary keys are `BIGINT GENERATED BY DEFAULT AS IDENTITY` (`int8`); use `pgd.public_id()` for server-generated external UUIDv7 identifiers. `TypeTable` primary keys stay manual `INTEGER` (`int4`).

### `fk` {#fk}

<!-- dorm:sig pgdorm:fk -->
```python title="signature"
def fk(
    target: object,
    *,
    on_delete: OnDelete,
    defer: DeferMode = DeferMode.NOT_DEFERRABLE,
    unique: bool | UniqueNulls = False,
    options: FkOptions | None = None,
    default: object = UNSET,
    immutable: bool = False,
    comment: str | None = None,
) -> _FieldReturn: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · +9 more
<!-- /dorm:sig -->

Declares a single-column foreign key referencing `target`. Pass the target `Table` or `TypeTable` class directly (e.g. `pgd.fk(StatusType, on_delete=pgd.enums.OnDelete.RESTRICT)` — pass the class, not `.col`, especially for `TypeTable` enums; an explicit `Table.column` is only needed when targeting a non-PK unique column). Automatically generates a supporting B-tree index (`options=pgd.FkOptions(auto_index=True)`, deduplicated against leftmost-prefix indexes) and supports `unique=True`, `immutable=True`, and `defer=pgd.enums.DeferMode.*` (`DEFERRABLE` / `INITIALLY DEFERRED`) constraints.

### `logical_fk` {#logical_fk}

<!-- dorm:sig pgdorm:logical_fk -->
```python title="signature"
def logical_fk(
    target: object,
    *,
    auto_index: bool = True,
    unique: bool | UniqueNulls = False,
    default: object = UNSET,
    immutable: bool = False,
    reason: str | None = None,
    comment: str | None = None,
) -> _FieldReturn: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Declares a logical (non-DDL) foreign key to an external `read_only=True` table (`pgd.logical_fk(LegacyCustomer)` or `pgd.logical_fk(AuthUser.id)`). Emits zero physical `FOREIGN KEY` DDL (keeping closed-world migrations intact), auto-creates a supporting B-tree index (`auto_index=True`, deduplicated against leftmost-prefix indexes), validates column type parity, enforces target-table naming (`<ref_col>` / `<role>_<ref_col>` when `ref_col` starts with `<ref_table>_`, otherwise `<ref_table>_<ref_col>` / `<role>_<ref_table>_<ref_col>`), supports `unique=True` and `immutable=True`, and enables auto-resolved `.join(...)` and `Select.include(...)`. See [Adopting Existing Databases](../assimilation/index.md).

### `self_fk` {#self_fk}

<!-- dorm:sig pgdorm:self_fk -->
```python title="signature"
def self_fk(
    *,
    on_delete: OnDelete,
    target_col: str | None = None,
    defer: DeferMode = DeferMode.NOT_DEFERRABLE,
    unique: bool | UniqueNulls = False,
    options: FkOptions | None = None,
    default: object = UNSET,
    immutable: bool = False,
    comment: str | None = None,
) -> _FieldReturn: ...
```

Used in: [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Declares an inline self-referential foreign key pointing to the table's own primary key (or `target_col`), eliminating the need for table-level `ForeignKey(...)` on tree/hierarchy models.

### `uuidv7` {#uuidv7}

<!-- dorm:sig pgdorm:uuidv7 -->
```python title="signature"
def uuidv7(*, client_generated: bool = False) -> ServerDefault: ...
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md)
<!-- /dorm:sig -->

Returns a native `DEFAULT uuidv7()` server default (or a client-generated UUIDv7 default when `client_generated=True`). See [Column Types & DDL](../story/04_column_types_and_ddl.md).

### `public_id` {#public_id}

<!-- dorm:sig pgdorm:public_id -->
```python title="signature"
@overload
def public_id(
    version: Literal[4, 7] = 7,
    *,
    server_managed: Literal[True] = True,
    init: Literal[False] = False,
    comment: str | None = None,
) -> _FieldReturn: ...

@overload
def public_id(
    version: Literal[4, 7] = 7,
    *,
    server_managed: Literal[False],
    default: UnsetType,
    comment: str | None = None,
) -> _FieldReturn: ...

@overload
def public_id(
    version: Literal[4, 7] = 7,
    *,
    server_managed: Literal[False],
    comment: str | None = None,
) -> _FieldReturn: ...
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md) · [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Declares a write-once external `UUID` column with `DEFAULT uuidv7()` (or `gen_random_uuid()` for `version=4`) and `UNIQUE NOT NULL`. Defaults to `server_managed=True, init=False`; pass `server_managed=False` (optionally with `default=pgd.UNSET`) to accept client- or legacy-supplied UUIDs on `INSERT` while keeping the column strictly immutable on `UPDATE`, `Patch`, and `ON CONFLICT DO UPDATE`. See [Column Types & DDL](../story/04_column_types_and_ddl.md) and [Adopting Existing Databases](../assimilation/index.md).

### `partition_key` {#partition_key}

<!-- dorm:sig pgdorm:partition_key -->
```python title="signature"
@overload
def partition_key(
    fk: PartitionStrategy | None = None,
    *,
    strategy: PartitionStrategy | None = None,
    comment: str | None = None,
) -> _FieldReturn: ...

@overload
def partition_key(
    fk: object,
    *,
    on_delete: OnDelete,
    strategy: PartitionStrategy | None = None,
    defer: DeferMode = DeferMode.NOT_DEFERRABLE,
    options: FkOptions | None = None,
    comment: str | None = None,
) -> _FieldReturn: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md) · [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Declares a partition key column on a range/list/hash partitioned table (optionally referencing a foreign key target). Pass `strategy=pgd.enums.PartitionStrategy.RANGE|LIST|HASH` (or positionally as `pgd.partition_key(pgd.enums.PartitionStrategy.RANGE)`) as a concise inline alternative to returning `pgd.PartitionBy(...)` from `__constraints__`. See [Partitioning Door Events](../story/15_partitioning_door_events.md).

### `constraint_name` {#constraint_name}

<!-- dorm:sig pgdorm:constraint_name -->
```python title="signature"
def constraint_name(
    table: type[object],
    *cols: ColBase,
    kind: ConstraintKind | None = None,
    check: Check | BoolPredicate | None = None,
) -> str: ...
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

Resolves the deterministic PostgreSQL constraint name (FK, unique, check, temporal, or PK) declared on a `Table` without touching private dunders. See [Online Migrations](../story/19_online_migrations.md).

### `index_name` {#index_name}

<!-- dorm:sig pgdorm:index_name -->
```python title="signature"
def index_name(
    table: type[object],
    *cols: ColBase | ExprBase | IndexCol,
    using: IndexMethod | IndexAccessMethod | None = None,
    where: BoolPredicate | None = None,
    partial: bool = False,
) -> str: ...
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)
<!-- /dorm:sig -->

Resolves the deterministic PostgreSQL index name (explicit or auto-FK) declared on a `Table` without touching private dunders. See [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

### `new_uuidv7` {#new_uuidv7}

<!-- dorm:sig pgdorm:new_uuidv7 -->
```python title="signature"
new_uuidv7 = uuid7
```
<!-- /dorm:sig -->

Generates a monotonic RFC 9562 UUIDv7 via stdlib `uuid.uuid7()` without a database round-trip.

### `generated` {#generated}

<!-- dorm:sig pgdorm:generated -->
```python title="signature"
def generated(
    expr: Callable[[_FieldReturn], ExprBase] | None = None,
    *,
    mode: GeneratedMode = GeneratedMode.VIRTUAL,
    init: Literal[False] = False,
    comment: str | None = None,
) -> _FieldReturn: ...
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · +1 more
<!-- /dorm:sig -->

Declares a generated column (`GENERATED ALWAYS AS (...) VIRTUAL` by default, or `STORED`). Pass an inline lambda expression (`pgd.generated(lambda t: t.first_name.concat(" ").concat(t.last_name))`) or pair bare `pgd.generated()` with a `pgd.Generated(cls.<col>, <expr>)` entry inside `@classmethod def __generated__(cls)`. Excluded from `__init__` and `INSERT` payloads.

### `created_at` {#created_at}

<!-- dorm:sig pgdorm:created_at -->
```python title="signature"
def created_at(*, init: Literal[False] = False, comment: str | None = None) -> _FieldReturn: ...
```

Used in: [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Dormitory Schema (Full Example)](dormitory-schema.md) · [Schema Guardrails & UniqueNulls](../story/field_notes_schema_guardrails.md)
<!-- /dorm:sig -->

Opt-in creation stamp: `timestamptz NOT NULL DEFAULT now()`. PostgreSQL fills it on `INSERT`, pgdorm never writes it, and `pgd.update(...).set(created_at=...)` raises `QueryBuildError`. Annotate it as `pgd.Col[datetime]`; it is excluded from `__init__`. Story: [Ch. 6 · No Double Bookings](../story/06_temporal_bookings.md).

### `updated_at` {#updated_at}

<!-- dorm:sig pgdorm:updated_at -->
```python title="signature"
def updated_at(
    *,
    ignore: Sequence[str] = (),
    init: Literal[False] = False,
    comment: str | None = None,
) -> _FieldReturn: ...
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Opt-in change stamp with the same DDL as `created_at`. Every pgdorm write that changes the row re-stamps it with `now()` at a fixed final position in the `SET` list: `pgd.update(...)` and `.patch(...)`, upsert `ON CONFLICT DO UPDATE`, and `MERGE ... WHEN MATCHED THEN UPDATE`. Two caveats, by design: `now()` is the **transaction** start time, and writers outside pgdorm (psql, other services) do not touch it. Use change data capture when you need a complete change history. Story: [Ch. 6 · No Double Bookings](../story/06_temporal_bookings.md).

### `Generated` {#Generated}

<!-- dorm:sig pgdorm:Generated -->
```python title="signature"
class Generated:
    col: ColBase
    expr: ExprNode
    expr_sql: str
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · +1 more
<!-- /dorm:sig -->

Typed binding between a `pgd.generated()` column descriptor and its typed `pgd.Expr[T]` expression, returned from `@classmethod def __generated__(cls) -> tuple[pgd.Generated, ...]`.

### `TableConstraint` {#TableConstraint}

<!-- dorm:sig pgdorm:TableConstraint -->
```python title="signature"
class TableConstraint: ...
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · +6 more
<!-- /dorm:sig -->

Union of all table-level constraint and partitioning descriptors returned from `@classmethod def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]`.

### `uuidv4` {#uuidv4}

<!-- dorm:sig pgdorm:uuidv4 -->
```python title="signature"
def uuidv4(*, client_generated: bool = False) -> ServerDefault: ...
```
<!-- /dorm:sig -->

PostgreSQL `gen_random_uuid()` default for random UUIDv4 keys (set `client_generated=True` to mint UUIDv4 values in Python).

### `current_date` {#current_date}

<!-- dorm:sig pgdorm:current_date -->
```python title="signature"
def current_date() -> ServerDefault: ...
```
<!-- /dorm:sig -->

PostgreSQL `CURRENT_DATE` server-side default for `date` columns.

### `discriminator` {#discriminator}

<!-- dorm:sig pgdorm:discriminator -->
```python title="signature"
def discriminator(
    target: object,
    *,
    on_delete: OnDelete = OnDelete.RESTRICT,
    auto_index: bool = True,
    init: Literal[False] = False,
    comment: str | None = None,
) -> _FieldReturn: ...
```

Used in: [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Declares an `IntEnum`/`TypeTable`-backed discriminator column for Single-Table Inheritance (STI). String discriminators are forbidden (`SchemaLintError`). See [Inheritance, Payments & Tasks](../story/07_inheritance_payments_tasks.md).

### `xmin` {#xmin}

<!-- dorm:sig pgdorm:xmin -->
```python title="signature"
def xmin(table: object) -> Col[int]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Returns a typed `Col[int]` descriptor for PostgreSQL's `xmin` system column on `table`, used for optimistic concurrency control.

---

## Table Constraints & Partitioning

> [!IMPORTANT]
> **Always return constraints from `@classmethod def __constraints__(cls)`**: `pgd.Unique`, `pgd.Index`, `pgd.Check`, `pgd.ForeignKey`, `pgd.TemporalUnique`, and `pgd.PartitionBy` **must** be returned in the tuple from `@classmethod def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]`. Never assign them as bare class attributes on a `Table` and never define `__indexes__`.

### `ForeignKey` {#ForeignKey}

<!-- dorm:sig pgdorm:ForeignKey -->
```python title="signature"
class ForeignKey(TableConstraint):
    local_refs: tuple[ColBase, ...]
    ref_cols: tuple[ColBase, ...]
    on_delete: OnDelete | SetNull
    defer: DeferMode
    auto_index: bool
    enforced: bool
    period: bool
    name: str | None
```

Used in: [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Declares a composite or table-level `FOREIGN KEY` constraint inside `__constraints__`. Supports `defer=pgd.enums.DeferMode.DEFERRED` / `IMMEDIATE`, `SetNull(...)` partial-column nullification, `enforced=False`, and `auto_index=True`.

### `FkOptions` {#FkOptions}

<!-- dorm:sig pgdorm:FkOptions -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class FkOptions:
    auto_index: bool = True
    enforced: bool = True
```

Used in: [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Optional foreign-key index and enforcement settings (`auto_index=True`, `enforced=True`) passed to `pgd.fk(..., options=pgd.FkOptions(...))`. See [Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md).

### `DeferMode` {#DeferMode}

<!-- dorm:sig pgdorm.typing:DeferMode -->
```python title="signature"
class DeferMode(StrEnum):
    NOT_DEFERRABLE = "not_deferrable"
    IMMEDIATE = "immediate"
    DEFERRED = "deferred"
```
<!-- /dorm:sig -->

PostgreSQL foreign-key deferrability mode (`NOT_DEFERRABLE`, `IMMEDIATE`, `DEFERRED`) passed to `pgd.fk(..., defer=...)`, `pgd.self_fk(..., defer=...)`, and `pgd.ForeignKey(..., defer=...)`. See [Hierarchy Regions & CTEs](../story/12_hierarchy_regions_cte.md).

### `Unique` {#Unique}

<!-- dorm:sig pgdorm:Unique -->
```python title="signature"
class Unique(TableConstraint):
    col_refs: tuple[ColBase, ...]
    nulls: UniqueNulls | None
    name: str | None
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Cookbook · Composite-FK Subtypes](../cookbook/composite-fk-subtypes.md) · [Dormitory Schema (Full Example)](dormitory-schema.md) · [TypeTable vs. ENUM Evolution](../story/field_notes_type_tables_and_enums.md)
<!-- /dorm:sig -->

Declares a `UNIQUE` constraint across one or more columns. Must be returned from `@classmethod def __constraints__(cls)` (never assigned as a bare class attribute).

### `Check` {#Check}

<!-- dorm:sig pgdorm:Check -->
```python title="signature"
class Check(TableConstraint):
    expr: ExprNode
    expr_sql: str
    enforced: bool
    name: str | None
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Dormitory Schema (Full Example)](dormitory-schema.md) · +1 more
<!-- /dorm:sig -->

Declares a `CHECK (<predicate>)` constraint returned from `@classmethod def __constraints__(cls)` (never assigned as a bare class attribute). Pass a typed `pgd.Expr[bool]` predicate such as `pgd.Check(cls.max_weight_kg >= 500)` — raw SQL strings are rejected.

### `Index` {#Index}

<!-- dorm:sig pgdorm:Index -->
```python title="signature"
class Index(TableConstraint):
    col_refs: tuple[ColBase | ExprBase | IndexCol, ...]
    include_refs: tuple[ColBase, ...]
    unique: bool
    nulls: UniqueNulls | None
    using: IndexMethod | IndexAccessMethod
    where_expr: ExprNode | None
    where_sql: str | None
    storage_params: tuple[tuple[str, str], ...]
    name: str | None
    @staticmethod
    def col(target: ColBase | ExprBase, *, opclass: str | None = None) -> IndexCol: ...
    @staticmethod
    def asc(
        target: ColBase | ExprBase,
        *,
        nulls_first: bool = False,
        nulls_last: bool = False,
        opclass: str | None = None,
    ) -> IndexCol: ...
    @staticmethod
    def desc(
        target: ColBase | ExprBase,
        *,
        nulls_first: bool = False,
        nulls_last: bool = False,
        opclass: str | None = None,
    ) -> IndexCol: ...
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · +4 more
<!-- /dorm:sig -->

Declares a B-tree, unique, expression, GIN/GiST/BRIN/Hash, or partial (`where=...`) index returned from `@classmethod def __constraints__(cls)` (never assigned as a bare class attribute or in `__indexes__`). Pass a typed `pgd.Expr[bool]` predicate to `where=...`.

### `TemporalUnique` {#TemporalUnique}

<!-- dorm:sig pgdorm:TemporalUnique -->
```python title="signature"
class TemporalUnique(TableConstraint):
    col_refs: tuple[ColBase, ...]
    name: str | None
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md) · [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Declares a PostgreSQL `UNIQUE (..., <range_col> WITHOUT OVERLAPS)` constraint returned from `@classmethod def __constraints__(cls)`.

### `PartitionBy` {#PartitionBy}

<!-- dorm:sig pgdorm:PartitionBy -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionBy(TableConstraint):
    strategy: PartitionStrategy
    columns: tuple[str, ...]
    col_refs: tuple[ColBase, ...] = ()
```

Used in: [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Configures declarative PostgreSQL partitioning (`PARTITION BY RANGE | LIST | HASH (...)`) on a `Table`. See [Partitioning Door Events](../story/15_partitioning_door_events.md).

### `SetNull` {#SetNull}

<!-- dorm:sig pgdorm:SetNull -->
```python title="signature"
class SetNull:
    columns: tuple[ColBase, ...]
```

Used in: [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Specifies PostgreSQL `ON DELETE SET NULL (<col_refs>)` for partial-column nullification on composite `ForeignKey` constraints.

---

## Registry & DTOs

### `Registry` {#Registry}

<!-- dorm:sig pgdorm:Registry -->
```python title="signature"
class Registry:
    @property
    def tables(self) -> tuple[AnyTable, ...]: ...
    @property
    def roles(self) -> tuple[Role, ...]: ...
    @property
    def extensions(self) -> tuple[Extension, ...]: ...
    def register(
        self,
        *items: RegistryItem,
        roles: Sequence[Role] = (),
        extensions: Sequence[Extension | str] = (),
    ) -> Registry: ...
    def replace(self, *items: RegistryItem) -> Registry: ...
    def freeze(self) -> FrozenRegistry: ...
    def schemas(self, *, default_schema: str | None = None) -> tuple[str, ...]: ...
    def describe(self, *, exclude_secret: bool = False) -> SchemaDescription: ...
    def to_svg_erd(self, *, focus: Sequence[AnyTable] | None = None) -> str: ...
```

Used in: [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 7 — The Foreman's Toolkit](../migrations/07_cli_and_ci_gates.md) · [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md) · +4 more
<!-- /dorm:sig -->

Mutable collector for a set of `Table` classes. Calling `.freeze()` validates schema-set uniqueness (`SchemaLintError` on duplicate physical tables, index names, `TypeTable` enum mappings, or constraint names) and returns an immutable `FrozenRegistry`.

### `FrozenRegistry` {#FrozenRegistry}

<!-- dorm:sig pgdorm.typing:FrozenRegistry -->
```python title="signature"
class FrozenRegistry:
    tables: tuple[AnyTable, ...]
    roles: tuple[Role, ...]
    extensions: tuple[Extension, ...]
    ir_specs: tuple[TableIrSpec, ...]
    def get(self, table_name: str, *, schema: str | None = None) -> AnyTable: ...
    def replace(self, *items: RegistryItem) -> Registry: ...
    def schemas(self, *, default_schema: str | None = None) -> tuple[str, ...]: ...
    def describe(self, *, exclude_secret: bool = False) -> SchemaDescription: ...
    def to_svg_erd(self, *, focus: Sequence[AnyTable] | None = None) -> str: ...
```
<!-- /dorm:sig -->

Immutable, validated snapshot of a `Registry` ready for DDL generation, migrations, and ERD rendering.

### `SchemaDescription` {#SchemaDescription}

<!-- dorm:sig pgdorm.typing:SchemaDescription -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaDescription:
    tables: tuple[TableDescription, ...]
    schemas: tuple[str, ...]
    roles: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()
```
<!-- /dorm:sig -->

Frozen semantic schema summary returned by `Registry.describe()` and `FrozenRegistry.describe()`, providing `.to_dict()` and `.to_markdown()` for AI coding agents and documentation tooling.

### `TableDescription` {#TableDescription}

<!-- dorm:sig pgdorm.typing:TableDescription -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TableDescription:
    schema: str | None
    table_name: str
    class_name: str
    kind: TableKind = "table"
    read_only: bool = False
    comment: str | None = None
    columns: tuple[ColumnDescription, ...] = ()
    foreign_keys: tuple[ForeignKeyDescription, ...] = ()
    enum_values: tuple[EnumMemberPair, ...] = ()
```
<!-- /dorm:sig -->

Per-table entry in `SchemaDescription.tables`, capturing schema, table name, comment, columns, foreign keys, RLS flag, and `TypeTable` flag.

### `ColumnDescription` {#ColumnDescription}

<!-- dorm:sig pgdorm.typing:ColumnDescription -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnDescription:
    name: str
    pg_type: str
    nullable: bool
    primary_key: bool = False
    unique: bool = False
    secret: bool = False
    immutable: bool = False
    server_managed: bool = False
    generated: Literal["virtual", "stored"] | None = None
    fk_target: str | None = None
    enum_values: tuple[EnumMemberPair, ...] = ()
    comment: str | None = None
```
<!-- /dorm:sig -->

Per-column entry in `TableDescription.columns`, capturing column name, PostgreSQL type, nullability, PK/unique/secret flags, and comment.

### `ForeignKeyDescription` {#ForeignKeyDescription}

<!-- dorm:sig pgdorm.typing:ForeignKeyDescription -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKeyDescription:
    column: str
    target_schema: str | None
    target_table: str
    target_column: str
    on_delete: str | None = None
    logical: bool = False
```
<!-- /dorm:sig -->

Per-foreign-key entry in `TableDescription.foreign_keys`, capturing local columns, target table, target columns, and `ON DELETE` action.

### `Create` {#Create}

<!-- dorm:sig pgdorm:Create -->
```python title="signature"
class Create[T: Table = Table]:
    @property
    def target(self) -> type[T]: ...
    def to_dict(self) -> dict[str, object]: ...
    def to_model(self, **overrides: object) -> T: ...
```

Used in: [Ch. 18 — The Booking Desk API](../story/18_web_api_and_telemetry.md) · [Cookbook · FastAPI Nested Endpoints](../cookbook/fastapi_nested_endpoints.md)
<!-- /dorm:sig -->

Typed creation DTO for `Pool.insert(...)` and `insert(...)`, omitting server-managed and generated columns and accepting both `pgd.UNSET` and `pydantic.MISSING` for omitted optional fields. See [Patch & Returning](../story/02_patch_and_returning.md).

### `Patch` {#Patch}

<!-- dorm:sig pgdorm:Patch -->
```python title="signature"
class Patch[T: Table = Table]:
    @property
    def target(self) -> type[T]: ...
    @property
    def dirty_mask(self) -> int: ...
    def dirty_fields(self) -> tuple[str, ...]: ...
    def get[V](self, col: ColBase[V]) -> V | UnsetType: ...
    def set[V](self, col: ColBase[V], value: V | UnsetType | MISSING) -> Patch[T]: ...
    def to_dict(self) -> dict[str, object]: ...
```

Used in: [Ch. 8 — The 3 AM Task Board](../story/08_transactions_locks_queue.md) · [Ch. 18 — The Booking Desk API](../story/18_web_api_and_telemetry.md) · [Cookbook · FastAPI Nested Endpoints](../cookbook/fastapi_nested_endpoints.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md) · +1 more
<!-- /dorm:sig -->

Typed partial-update DTO distinguishing omitted fields (`UNSET` or `pydantic.MISSING`) from explicit `None` (`NULL`) values. Used with `Update.patch(...)`, `Pool.update(instance, patch)` (auto-`xmin` guarded when `instance.xmin` is present), and `Pool.update_versioned(...)`.

### `UNSET` {#UNSET}

<!-- dorm:sig pgdorm:UNSET -->
```python title="signature"
UNSET = UnsetType()
```

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Singleton sentinel indicating an omitted field in a `Patch` or column default.

### `UnsetType` {#UnsetType}

<!-- dorm:sig pgdorm.typing:UnsetType -->
```python title="signature"
class UnsetType: ...
```

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md)
<!-- /dorm:sig -->

Type of the `UNSET` sentinel.

---

## Custom Types & PostgreSQL Type Markers

### `TypeDecorator` {#TypeDecorator}

<!-- dorm:sig pgdorm:TypeDecorator -->
```python title="signature"
class TypeDecorator[PyT, DbT]:
    impl: str = "text"
    def process_bind_param(self, value: PyT) -> DbT: ...
    def process_result_value(self, value: DbT) -> PyT: ...
    def validate_value(self, value: PyT) -> PyT: ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md) · [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

Base class for user-defined Python-to-PostgreSQL value codecs. Subclass and attach via `Annotated[PyT, MyDecorator()]`.

### `CustomType` {#CustomType}

<!-- dorm:sig pgdorm:CustomType -->
```python title="signature"
class CustomType:
    pg_type: str
    extension: Extension | None
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

`Annotated` metadata marker that maps a Python field to an arbitrary PostgreSQL type name (e.g., `Annotated[str, CustomType("citext")]`).

### `Int2` {#Int2}

<!-- dorm:sig pgdorm:Int2 -->
```python title="signature"
type Int2 = Annotated[int, _PgMarker("int2")]
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Dormitory Schema (Full Example)](dormitory-schema.md) · [TypeTable vs. ENUM Evolution](../story/field_notes_type_tables_and_enums.md)
<!-- /dorm:sig -->

Maps a Python `int` field to PostgreSQL `SMALLINT` (`int2`).

### `Int4` {#Int4}

<!-- dorm:sig pgdorm:Int4 -->
```python title="signature"
type Int4 = Annotated[int, _PgMarker("int4")]
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md) · [Dormitory Schema (Full Example)](dormitory-schema.md) · +1 more
<!-- /dorm:sig -->

Maps a Python `int` field to PostgreSQL `INTEGER` (`int4`).

### `BigInt` {#BigInt}

<!-- dorm:sig pgdorm:BigInt -->
```python title="signature"
type BigInt = Annotated[int, _PgMarker("int8")]
```

Used in: [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md)
<!-- /dorm:sig -->

Maps a Python `int` field to PostgreSQL `BIGINT` (`int8`).

### `Oid8` {#Oid8}

<!-- dorm:sig pgdorm:Oid8 -->
```python title="signature"
type Oid8 = Annotated[int, _PgMarker("oid8")]
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Maps a Python `int` field or expression to PostgreSQL's 64-bit unsigned object identifier type `oid8` (binary wire codec, range `0..2**64 - 1`). Also exported from `pgdorm.typing`.

### `Xid8` {#Xid8}

<!-- dorm:sig pgdorm:Xid8 -->
```python title="signature"
type Xid8 = Annotated[int, _PgMarker("xid8")]
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Maps a Python `int` field or expression to PostgreSQL's 64-bit full transaction ID type `xid8` (binary wire codec, range `0..2**64 - 1`). Also exported from `pgdorm.typing`.

### `PgLsn` {#PgLsn}

<!-- dorm:sig pgdorm:PgLsn -->
```python title="signature"
type PgLsn = Annotated[str, _PgMarker("pg_lsn")]
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

### `Interval` {#Interval}

<!-- dorm:sig pgdorm:Interval -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Interval:
    months: int = 0
    days: int = 0
    microseconds: int = 0
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Exact lossless representation of PostgreSQL's 16-byte `interval` value (`months`, `days`, `microseconds`). Unlike Python's `datetime.timedelta`, `Interval` preserves calendar months without silently folding 1 month into 30 days. Use `Interval.from_timedelta(...)` and `.to_timedelta()` (which raises `ValueError` when `months != 0`) to convert when appropriate.

Maps a Python `str` field or expression (formatted as `HEX/HEX`, e.g. `"0/16B3748"`) to PostgreSQL's Write-Ahead Log sequence number type `pg_lsn` over binary wire encoding. Also exported from `pgdorm.typing`.

### `Tid` {#Tid}

<!-- dorm:sig pgdorm:Tid -->
```python title="signature"
type Tid = Annotated[tuple[int, int], _PgMarker("tid")]
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Maps a Python `tuple[int, int]` (`(block_number, offset_number)`) field or expression to PostgreSQL's physical tuple identifier type `tid` (6-byte binary wire codec). Also exported from `pgdorm.typing`.

### `Float4` {#Float4}

<!-- dorm:sig pgdorm:Float4 -->
```python title="signature"
type Float4 = Annotated[float, _PgMarker("float4")]
```
<!-- /dorm:sig -->

Maps a Python `float` field to PostgreSQL `REAL` (`float4`).

### `Numeric` {#Numeric}

<!-- dorm:sig pgdorm:Numeric -->
```python title="signature"
class Numeric:
    precision: int
    scale: int | None
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

`Annotated` metadata marker for `Decimal` fields, emitting `NUMERIC(precision)` or `NUMERIC(precision, scale)`.

### `MaxLen` {#MaxLen}

<!-- dorm:sig pgdorm:MaxLen -->
```python title="signature"
class MaxLen:
    length: int
```

Used in: [Dormitory Schema (Full Example)](dormitory-schema.md)
<!-- /dorm:sig -->

`Annotated` metadata marker for `str` fields, emitting `VARCHAR(length)`.

### `Collate` {#Collate}

<!-- dorm:sig pgdorm:Collate -->
```python title="signature"
class Collate:
    name: str
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md)
<!-- /dorm:sig -->

`Annotated` metadata marker for `str` fields binding an explicit PostgreSQL collation (for example `Annotated[str, pgd.Collate("ops.room_natural")]`). See [Advanced PG Evolution](../migrations/06_advanced_pg_evolution.md).

### `Timestamp` {#Timestamp}

<!-- dorm:sig pgdorm:Timestamp -->
```python title="signature"
type Timestamp = Annotated[datetime, _PgMarker("timestamp")]
```
<!-- /dorm:sig -->

Maps a `datetime` field to `TIMESTAMP WITHOUT TIME ZONE` (bare `datetime` defaults to `TIMESTAMPTZ`).

### `Inet` {#Inet}

<!-- dorm:sig pgdorm:Inet -->
```python title="signature"
type Inet = Annotated[IPv4Address | IPv6Address | IPv4Interface | IPv6Interface, _PgMarker("inet")]
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Type alias for PostgreSQL `INET` host/interface values (`IPv4Address | IPv6Address | IPv4Interface | IPv6Interface`). Also exported from `pgdorm.typing`.

### `Cidr` {#Cidr}

<!-- dorm:sig pgdorm:Cidr -->
```python title="signature"
type Cidr = Annotated[IPv4Network | IPv6Network, _PgMarker("cidr")]
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Type alias for PostgreSQL `CIDR` network blocks (`IPv4Network | IPv6Network`). Also exported from `pgdorm.typing`.

### `PgInfinity` {#PgInfinity}

<!-- dorm:sig pgdorm.enums:PgInfinity -->
```python title="signature"
class PgInfinity(StrEnum):
    POSITIVE = "infinity"
    NEGATIVE = "-infinity"
```
<!-- /dorm:sig -->

Lossless PostgreSQL `'infinity'` / `'-infinity'` sentinel (`POSITIVE` / `NEGATIVE`) for `DATE`, `TIMESTAMP`, `TIMESTAMPTZ`, and unbounded `Range` endpoints. Exported from `pgdorm.enums` and `pgdorm.typing`.

### `Range` {#Range}

<!-- dorm:sig pgdorm:Range -->
```python title="signature"
class Range[T]:
    lower: T | None
    upper: T | None
    lower_inc: bool
    upper_inc: bool
    empty: bool
```

Used in: [Ch. 5 — Group Bookings & Folios](../story/05_joins_and_folios.md) · [Ch. 6 — No Double Bookings](../story/06_temporal_bookings.md) · [Ch. 7 — Payments & Chores](../story/07_inheritance_payments_tasks.md) · [Ch. 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md) · +16 more
<!-- /dorm:sig -->

Immutable representation of PostgreSQL range types (`int4range`, `int8range`, `numrange`, `daterange`, `tsrange`, `tstzrange`). See [Temporal Bookings](../story/06_temporal_bookings.md).

### `Point` {#Point}

<!-- dorm:sig pgdorm:Point -->
```python title="signature"
class Point:
    x: float
    y: float
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Native PostgreSQL `point` coordinate pair `(x, y)` with finite float validation and wire codec support. See [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md).

### `Box` {#Box}

<!-- dorm:sig pgdorm:Box -->
```python title="signature"
class Box:
    high: Point
    low: Point
    @classmethod
    def from_bounds(cls, x1: float, y1: float, x2: float, y2: float) -> Box: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Native PostgreSQL `box` rectangle canonicalized to opposite `(high, low)` `Point` corners (with `Box.from_bounds(x1, y1, x2, y2)` helper). See [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md).

### `JsonValue` {#JsonValue}

<!-- dorm:sig pgdorm.typing:JsonValue -->
```python title="signature"
type JsonValue = JsonScalar | Sequence[JsonValue] | Mapping[str, JsonValue]
```
<!-- /dorm:sig -->

Recursive type alias for any JSON-compatible value.

### `JsonObject` {#JsonObject}

<!-- dorm:sig pgdorm.typing:JsonObject -->
```python title="signature"
type JsonObject = Mapping[str, JsonValue]
```
<!-- /dorm:sig -->

Type alias for a JSON object (`dict[str, JsonValue]`).

### `JsonMode` {#JsonMode}

<!-- dorm:sig pgdorm.typing:JsonMode -->
```python title="signature"
class JsonMode(StrEnum):
    CLIENT = "client"
    SERVER = "server"
```
<!-- /dorm:sig -->

Controls whether `Pool.json(...)` / `Pool.json_one(...)` aggregates JSON inside PostgreSQL via decorrelated CTEs (`JsonMode.SERVER`, default) or serializes decoded wire cells on the client (`JsonMode.CLIENT`, explicit opt-in). See [Wire & JSON](../story/field_notes_wire_and_json.md).

### `TsVector` {#TsVector}

<!-- dorm:sig pgdorm:TsVector -->
```python title="signature"
type TsVector = Annotated[str, _PgMarker("tsvector")]
```

Used in: [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md)
<!-- /dorm:sig -->

Maps a `str` field to PostgreSQL `tsvector` for full-text search.

### `TsQuery` {#TsQuery}

<!-- dorm:sig pgdorm:TsQuery -->
```python title="signature"
type TsQuery = Annotated[str, _PgMarker("tsquery")]
```
<!-- /dorm:sig -->

Maps a `str` field or parameter to PostgreSQL `tsquery`.

### `PgValue` {#PgValue}

<!-- dorm:sig pgdorm.typing:PgValue -->
```python title="signature"
type PgValue = PgScalar | Range[object] | Sequence[object] | Mapping[str, object]
```
<!-- /dorm:sig -->

Union of all Python values accepted as bind parameters by the binary wire encoder.

---

## Typed JSONB, Extension Author Toolkit & Temporal Constraints

### `jsonb` {#jsonb}

<!-- dorm:sig pgdorm:jsonb -->
```python title="signature"
def jsonb(
    *,
    default: object = UNSET,
    default_factory: Callable[[], object] | None = None,
    index: bool = False,
    immutable: bool = False,
    secret: bool = False,
    comment: str | None = None,
) -> _FieldReturn: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Declares a typed, Pydantic-validated PostgreSQL `JSONB` column backed by a `BaseModel` (non-`RootModel`), `@dataclass`, or discriminated `Union`. Pass `index=True` to emit a `GIN` index automatically. Untyped `dict` / `JsonObject` columns remain forbidden. See [Extensions, Typed JSONB & Temporal Constraints](../guide/extensions-and-jsonb.md).

### `Extension` {#Extension}

<!-- dorm:sig pgdorm:Extension -->
```python title="signature"
class Extension:
    name: str
    schema: str | None
    version: str | None
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Declares a PostgreSQL extension dependency (`name`, optional `schema`, optional `version`) for `pgd.Registry(extensions=...)`, `CustomType`, `IndexAccessMethod`, `InfixOp`, or `ExternalPartition`. Automatically installed by `pool.create_all(...)` and tracked by `pgdorm.migrate`.

### `IndexAccessMethod` {#IndexAccessMethod}

<!-- dorm:sig pgdorm:IndexAccessMethod -->
```python title="signature"
class IndexAccessMethod:
    name: str
    extension: Extension | None
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Declares a custom PostgreSQL index access method (for example `hnsw`, `ivfflat`, or `bm25`) with an optional owning `pgd.Extension`, accepted by `pgd.Index(using=...)` and `pgd.Exclude(using=...)`.

### `InfixOp` {#InfixOp}

<!-- dorm:sig pgdorm:InfixOp -->
```python title="signature"
class InfixOp[R](InfixOpBase):
    returns: type[R]
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Typed infix PostgreSQL operator descriptor (`symbol`, `returns`, optional `extension`) used with `Expr.op(operator, rhs)` and `pgd.Exclude((col, operator), ...)` so GiST, GIN, HNSW, and IVFFlat operator classes fire directly from typed queries.

### `TemporalForeignKey` {#TemporalForeignKey}

<!-- dorm:sig pgdorm:TemporalForeignKey -->
```python title="signature"
class TemporalForeignKey(ForeignKey): ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Declares a PostgreSQL temporal `FOREIGN KEY (key..., PERIOD range_col) REFERENCES ... (key..., PERIOD ref_range)` constraint inside `Table.__constraints__`. Rejects `OnDelete.RESTRICT` at class-definition time because PostgreSQL rejects `ON DELETE RESTRICT` on `PERIOD` foreign keys.

### `Exclude` {#Exclude}

<!-- dorm:sig pgdorm:Exclude -->
```python title="signature"
class Exclude(TableConstraint):
    elements: tuple[tuple[ColBase, str | InfixOpBase], ...]
    using: IndexMethod | IndexAccessMethod
    where_expr: ExprNode | None
    where_sql: str | None
    name: str | None
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Declares a PostgreSQL `EXCLUDE USING <method> (col WITH op, ...) [WHERE (...)]` constraint inside `Table.__constraints__`, supporting both standard `IndexMethod` values and custom `IndexAccessMethod` descriptors.

### `ExternalPartition` {#ExternalPartition}

<!-- dorm:sig pgdorm:ExternalPartition -->
```python title="signature"
class ExternalPartition(TableConstraint):
    extension: Extension
    columns: tuple[str, ...]
    col_refs: tuple[ColBase | str, ...]
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Declares extension-managed partitioning (such as hypertables) inside `Table.__constraints__` via `pgd.ExternalPartition(EXT, cls.recorded_at)`: records the extension dependency and composite partition primary key without emitting native PostgreSQL `PARTITION BY` DDL.

### `RegConfig` {#RegConfig}

<!-- dorm:sig pgdorm:RegConfig -->
```python title="signature"
type RegConfig = Annotated[str, _PgMarker("regconfig")]
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

PostgreSQL `regconfig` text-search configuration type marker (`Annotated[str, ...]`) accepted by `pgd.cast(..., pgd.RegConfig)`, `pgd.lit(..., pg_type=pgd.RegConfig)`, and `pgd.ts_headline(..., config=...)`.

---

## ERD & Engine Introspection

### `to_svg_erd` {#to_svg_erd}

<!-- dorm:sig pgdorm:to_svg_erd -->
```python title="signature"
def to_svg_erd(
    *items: AnyTable | HasTables | Iterable[AnyTable],
    focus: Sequence[AnyTable] | None = None,
) -> str: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Validates the schema set (`SchemaLintError` on collisions) and renders a deterministic pure-Python SVG Entity-Relationship Diagram.

Pass `focus=(...)` to draw an *excerpt*: the focus tables in full with a highlighted border and a `NEW` tag, their direct foreign-key neighbours faded with key columns only, and every other table left out. The Renovations tutorial uses this to show each step's additions in context.

### `engine_version` {#engine_version}

<!-- dorm:sig pgdorm.runtime:engine_version -->
```python title="signature"
def engine_version() -> str: ...
```
<!-- /dorm:sig -->

Returns the installed `pgdorm` package version string.

### `min_postgres_version` {#min_postgres_version}

<!-- dorm:sig pgdorm.runtime:min_postgres_version -->
```python title="signature"
def min_postgres_version() -> int: ...
```
<!-- /dorm:sig -->

Returns the minimum supported PostgreSQL `server_version_num` (see [Requirements](../guide/first-shift.md#requirements)).

## Server Defaults

### `ServerDefault` {#ServerDefault}

<!-- dorm:sig pgdorm:ServerDefault -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ServerDefault:
    sql: str | None = None
    is_identity: bool = False
    client_factory: Callable[[], object] | None = None
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Typed marker for a PostgreSQL server-side column default expression.

## Session Settings

### `setting` {#setting}

<!-- dorm:sig pgdorm:setting -->
```python title="signature"
def setting[T: SettingValue](name: str, value_type: type[T]) -> Setting[T]: ...
```

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Declares a typed PostgreSQL GUC descriptor (`Setting[T]`) for RLS policies (`SETTING.current()`) and transaction-scoped `TxOptions(local_settings={SETTING: value})` or `Pool.as_role(..., local_settings={SETTING: value})` bindings.

---

## Declarative RBAC & Row-Level Security

See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `Role` {#Role}

<!-- dorm:sig pgdorm:Role -->
```python title="signature"
class Role:
    name: str
    grants: tuple[Grant, ...]
    required_settings: tuple[SettingBase, ...]
    def grant(self, *grants: Grant) -> Role: ...
    def require_settings(self, *settings: SettingBase) -> Role: ...
```

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Declarative PostgreSQL capability role (`NOLOGIN NOBYPASSRLS`, zero passwords) carrying immutable `pgd.Grant` entries and registered via `pgd.Registry(..., roles=...)`.

### `Grant` {#Grant}

<!-- dorm:sig pgdorm:Grant -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Grant:
    kind: str  # "schema" | "table" | "tables" | "sequences"
    schema_name: str
    table_name: str | None = None
    privileges: tuple[Privilege, ...] = ()
    include_schema: bool = True
    include_sequences: bool = True
    default_privileges: bool = True
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Declarative PostgreSQL privilege grant attached to a `pgd.Role` via `Grant.schema(...)`, `Grant.table(...)`, `Grant.tables(...)`, or `Grant.sequences(...)`.

### `Policy` {#Policy}

<!-- dorm:sig pgdorm:Policy -->
```python title="signature"
class Policy:
    name: str
    cmd: PolicyCmd
    permissive: bool
    roles: tuple[str, ...]
    using_sql: str | None
    with_check_sql: str | None
    using_expr: ExprNode | None
    with_check_expr: ExprNode | None
    using_delegate: PolicyOf | None
    with_check_delegate: PolicyOf | None
    subquery_checks: tuple[PolicySubqueryCheck, ...]
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Declarative Row-Level Security policy declared inside `Table.__constraints__(cls)` (automatically enabling `ENABLE + FORCE ROW LEVEL SECURITY`, supporting correlated `EXISTS`/`IN` subqueries, and enforcing static leftmost-index linting).

### `policy_of` {#policy_of}

<!-- dorm:sig pgdorm:policy_of -->
```python title="signature"
def policy_of(
    target: type[object],
    *,
    cmd: PolicyCmd = PolicyCmd.ALL,
    via: ColBase | None = None,
) -> PolicyOf: ...
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Delegates a child table's `pgd.Policy` clause (`using=` or `with_check=`) to a parent `pgd.Table`'s policies for `cmd`, compiling to an indexed correlated `EXISTS` predicate that combines matching permissive (`OR`) and restrictive (`AND`) parent policies and inherits `allow_seq_scan()` opt-outs.

### `PolicyOf` {#PolicyOf}

<!-- dorm:sig pgdorm.typing:PolicyOf -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PolicyOf:
    target: type[object]
    cmd: PolicyCmd = PolicyCmd.ALL
    via: ColBase | None = None
```
<!-- /dorm:sig -->

Deferred RLS policy delegation descriptor returned by `pgd.policy_of(...)` and resolved during child table class finalization.

### `Privilege` {#Privilege}

<!-- dorm:sig pgdorm.enums:Privilege -->
```python title="signature"
class Privilege(StrEnum):
    USAGE = "USAGE"
    CREATE = "CREATE"
    SELECT = "SELECT"
    INSERT = "INSERT"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
    TRUNCATE = "TRUNCATE"
    REFERENCES = "REFERENCES"
    TRIGGER = "TRIGGER"
    ALL = "ALL"
```
<!-- /dorm:sig -->

Strict `StrEnum` of PostgreSQL schema, table, and sequence privilege keywords (`USAGE`, `CREATE`, `SELECT`, `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE`, `REFERENCES`, `TRIGGER`, `ALL`). Exported from `pgdorm.enums`.

### `DefaultPrivilegeObject` {#DefaultPrivilegeObject}

<!-- dorm:sig pgdorm.enums:DefaultPrivilegeObject -->
```python title="signature"
class DefaultPrivilegeObject(StrEnum):
    TABLES = "TABLES"
    SEQUENCES = "SEQUENCES"
```
<!-- /dorm:sig -->

Strict `StrEnum` targeting future objects in `ALTER DEFAULT PRIVILEGES` (`TABLES`, `SEQUENCES`). Exported from `pgdorm.enums`.




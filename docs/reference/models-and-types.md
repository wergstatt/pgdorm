# Models & Types

`pgdorm` models are slot-backed Python classes (`__slots__`, zero `__dict__`) that compile directly to PostgreSQL DDL and Rust IR specs.

See [Hello Dorm](../story/01_hello_dorm.md), [Column Types & DDL](../story/04_column_types_and_ddl.md), [Temporal Bookings](../story/06_temporal_bookings.md), [Inheritance, Payments & Tasks](../story/07_inheritance_payments_tasks.md), and [Partitioning Door Events](../story/15_partitioning_door_events.md).

---

## Agent Quick-Reference Cheat Sheet {#agent-quick-reference-cheat-sheet}

| Need | Exact `pgdorm` API |
| :--- | :--- |
| **Primary key** | `widget_id: pg.Col[int] = pg.pk(default=pg.identity())` (or `pg.Col[UUID] = pg.pk(default=pg.uuidv7())`); permanent tables declare `<table_name>_id`. |
| **Foreign key (`Table` / `TypeTable`)** | `status_id: pg.Col[StatusType] = pg.fk(StatusType, on_delete=pg.enums.OnDelete.RESTRICT)` — pass the `Table` / `TypeTable` class directly (not `.col`). |
| **Constraints & indexes** | Return `pg.Unique(...)`, `pg.Index(..., where=...)`, and `pg.Check(predicate)` from `@classmethod def __constraints__(cls) -> tuple[pg.TableConstraint, ...]` — **never** assign them as bare class attributes or define `__indexes__`. |
| **Typed predicates (`Check` / partial `Index`)** | Pass a typed `pg.Expr[bool]` (`pg.Check(cls.amount >= 0)`, `pg.Index(cls.email, where=cls.deleted_at.is_null())`), never raw SQL strings. |
| **Queries & writes** | `pg.select(Table).columns(Table.a, Table.b)`, single-arg `.where((Table.a == 1) & (Table.b > 0))` (combine with `&` / `\|`), and `pg.insert(Table).values(Table(...))`. |
| **Versioned migrations** | Pass `migrations=pgm.discover_migrations("migrations")` in `pgm.MigrationApp(...)` to load `.json` / `.py` revisions. |

---

## Python → PostgreSQL Type Map {#python-to-postgresql-type-map}

Every `pg.Col[T]` annotation resolves statically to a deterministic PostgreSQL column type:

| Python Annotation (`pg.Col[...]`) | PostgreSQL Type | Notes |
| :--- | :--- | :--- |
| `bool` | `boolean` (`bool`) | `NOT NULL` by default |
| `int` | `bigint` (`int8`) | Default entity PK & integer width |
| `pg.Int2` / `pg.Int4` / `pg.BigInt` | `smallint` / `integer` / `bigint` | Explicit integer widths (`int2` / `int4` / `int8`) |
| `float` / `pg.Float4` | `double precision` (`float8`) / `real` (`float4`) | IEEE-754 floating point |
| `Decimal` / `pg.Numeric(p, s)` / `col(precision=p, scale=s)` | `numeric` / `numeric(p, s)` | Exact fixed-point decimal |
| `str` / `pg.MaxLen(n)` / `col(max_len=n)` | `text` / `varchar(n)` | Unbounded `text` unless bounded |
| `bytes` | `bytea` | Binary wire pass-through |
| `UUID` | `uuid` | Pair with `pg.uuidv7()` or `pg.uuidv4()` |
| `date` / `time` | `date` / `time` | Calendar date / time-of-day |
| `datetime` | `timestamptz` | Timezone-aware by default |
| `pg.Timestamp` | `timestamp` | Naive `TIMESTAMP WITHOUT TIME ZONE` |
| `timedelta` | `interval` | Native PostgreSQL interval |
| `IPv4Address` / `IPv6Address` / `IPv4Interface` / `IPv6Interface` | `inet` | `ipaddress` stdlib types |
| `T \| None` | *nullable* `<pg_type>` | Omit `\| None` for `NOT NULL` |
| `list[T]` | `<pg_type>[]` | 1-D arrays only (multi-dimensional arrays are rejected) |
| `IntEnum` (with `pg.TypeTable`) | `integer` (`int4`) | `StrEnum` columns raise `SchemaLintError` |
| `pg.Range[int \| date \| datetime]` | `int8range` / `daterange` / `tstzrange` | `pg.Range[pg.Int4]` → `int4range` |
| `pg.Json[T]` / `pg.Jsonb[T]` | `json` / `jsonb` | `dict`/`list` in base wheel; dataclass/Pydantic targets need `pgdorm[pydantic]` |
| `pg.TsVector` | `tsvector` | Full-text search vector (often paired with `pg.Generated`) |
| `Annotated[str, pg.CustomType(pg_type="...")]` | Arbitrary PG / extension type | e.g., `citext`, `ltree`, `vector(384)`, or legacy `DOMAIN`s |

---

## Tables & Columns

### `AnyTable` {#AnyTable}

<!-- dorm:sig pgdorm:AnyTable -->
```python title="signature"
type AnyTable = type[Table | TypeTable]
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Ch. 21 — Views, Functions & Triggers](../story/21_programmable_postgres.md) · [Renovations Ch. 0 — The Internship](../migrations/00_internship.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · +9 more
<!-- /dorm:sig -->

Union alias (`type[Table] | type[TypeTable]`) accepted by schema, DDL, and read-query APIs (`create_all`, `drop_all`, `to_svg_erd`, `Registry`, `select`, `join`, `plan_migration`).

### `Table` {#Table}

<!-- dorm:sig pgdorm:Table -->
```python title="signature"
class Table(metaclass=TableMeta):
    @property
    def xmin(self) -> int | None: ...
    @classmethod
    def alias(cls, name: str) -> type[Self]: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · +10 more
<!-- /dorm:sig -->

Base class for all `pgdorm` entity tables. Derives the PostgreSQL table name strictly in singular `snake_case` from the class name (explicit `name="..."` overrides raise `SchemaLintError`). Enforces own-PK hygiene (`<table_name>_id`), disjoint `TypeTable` naming, and `__slots__` layout. Supports class keyword options such as `schema=`, `temp=`, `on_commit=`, `partition_by=`, and `inherits=` / `discriminator_value=` for class-table inheritance.

### `TypeTable` {#TypeTable}

<!-- dorm:sig pgdorm:TypeTable -->
```python title="signature"
class TypeTable(_TypeTableBase, IntEnum, metaclass=TypeTableMeta): ...
```

Used in: [Renovations Ch. 6 — Wings, Policies & Living Lookups](../migrations/06_advanced_pg_evolution.md) · [7 · Schema Guardrails & UniqueNulls](../story/field_notes_schema_guardrails.md) · [2 · TypeTable vs. ENUM Evolution](../story/field_notes_type_tables_and_enums.md)
<!-- /dorm:sig -->

Base class for lookup / enum-backed reference tables. Subclass names must end with `Type` (`_type`), use an `int4` primary key, and declare a unique `code` column. Raises `SchemaLintError` on naming or `IntEnum` mapping collisions. See [Type Tables & Enums](../story/field_notes_type_tables_and_enums.md).

### `Col` {#Col}

<!-- dorm:sig pgdorm:Col -->
```python title="signature"
class Col[T](ColBase, _ExprOpsMixin[T], ValueExpr[T]):
    def alias(self, name: str) -> Expr[T]: ...
    def in_any(
        self,
        values: Sequence[T] | ParamRef[Sequence[T]] | ParamRef[list[T]] | UntypedParamRef,
    ) -> Expr[bool]: ...
    def ne_all(self, values: Sequence[T]) -> Expr[bool]: ...
    def overlaps(self, other: TypedOperand[T]) -> Expr[bool]: ...
    def contains(self, other: ExprArg) -> Expr[bool]: ...
    def to(self, value: TypedOperand[T] | UnsetType) -> Assign: ...
    @classmethod
    def from_resolved(
        cls,
        *,
        name: str,
        resolved: ResolvedColType,
        owner: TableRef,
        spec: _FieldSpec,
        pg_type: str | None = None,
        nullable: bool | None = None,
        py_type: TypeFormLike | UnsetType | None = UNSET,
        enum_type: type[Enum] | UnsetType | None = UNSET,
    ) -> ColBase: ...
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

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · +10 more
<!-- /dorm:sig -->

Typed column descriptor bound to a `Table` class attribute. Accessing `MyTable.column_name` returns a `Col[T]` that supports typed comparison, arithmetic, ordering (`.asc()`, `.desc()`), JSONB, and full-text operators; accessing the same attribute on an instance returns the hydrated Python value `T`.

### `col` {#col}

<!-- dorm:sig pgdorm:col -->
```python title="signature"
def col(  # noqa: PLR0913
    *,
    unique: bool = False,
    nulls: UniqueNulls | None = None,
    index: bool = False,
    max_len: int | None = None,
    precision: int | None = None,
    scale: int | None = None,
    server_managed: bool = False,
    secret: bool = False,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
    default_factory: Callable[[], PgValue] | None = None,
    comment: str | None = None,
) -> Any: ...
```

Used in: [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md) · [Ch. 16 — The Polar Bears Arrive](../story/16_arrow_polars_analytics.md) · [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · +14 more
<!-- /dorm:sig -->

Declares column metadata on a `Table` field: uniqueness (`unique`), server-populated values (`server_managed`), redaction in `repr`/logs (`secret`), and literal, server-side, or client-side defaults.

### `pk` {#pk}

<!-- dorm:sig pgdorm:pk -->
```python title="signature"
def pk(
    *,
    default: ServerDefault | UnsetType = UNSET,
    manual: bool = False,
    server_managed: bool = False,
) -> Any: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · +10 more
<!-- /dorm:sig -->

Marks a field as the table's primary key (`<table_name>_id`). Entity `int` PKs default to `BIGINT` (`int8`); `TypeTable` PKs default to `INTEGER` (`int4`). Pair with `pg.pk(default=pg.identity())` or `pg.pk(default=pg.uuidv7())`.

### `fk` {#fk}

<!-- dorm:sig pgdorm:fk -->
```python title="signature"
def fk(  # noqa: PLR0913
    target: ColBase | TableRef,
    *,
    on_delete: OnDelete,
    auto_index: bool = True,
    unique: bool = False,
    nulls: UniqueNulls | None = None,
    deferrable: bool = False,
    initially_deferred: bool = False,
    enforced: bool = True,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
) -> Any: ...
```

Used in: [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · [Renovations Ch. 8 — Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md) · +5 more
<!-- /dorm:sig -->

Declares a single-column foreign key referencing `target`. Pass the target `Table` or `TypeTable` class directly (e.g. `pg.fk(StatusType, on_delete=pg.enums.OnDelete.RESTRICT)` — pass the class, not `.col`, especially for `TypeTable` enums; an explicit `Table.column` is only needed when targeting a non-PK unique column). Automatically generates a supporting B-tree index (`auto_index=True`, deduplicated against leftmost-prefix indexes) and supports `unique=True` and `DEFERRABLE` / `INITIALLY DEFERRED` constraints.

### `self_fk` {#self_fk}

<!-- dorm:sig pgdorm:self_fk -->
```python title="signature"
def self_fk(  # noqa: PLR0913
    target_col: str | None = None,
    *,
    on_delete: OnDelete,
    auto_index: bool = True,
    unique: bool = False,
    nulls: UniqueNulls | None = None,
    deferrable: bool = False,
    initially_deferred: bool = False,
    enforced: bool = True,
    default: PgValue | ServerDefault | ServerDefaultExprBase | UnsetType = UNSET,
) -> Any: ...
```
<!-- /dorm:sig -->

Declares an inline self-referential foreign key pointing to the table's own primary key (or `target_col`), eliminating the need for table-level `ForeignKey(...)` on tree/hierarchy models.

### `identity` {#identity}

<!-- dorm:sig pgdorm:identity -->
```python title="signature"
def identity() -> ServerDefault: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · +10 more
<!-- /dorm:sig -->

Returns a PostgreSQL `GENERATED BY DEFAULT AS IDENTITY` server default for `pk(default=identity())`.

### `uuidv7` {#uuidv7}

<!-- dorm:sig pgdorm:uuidv7 -->
```python title="signature"
def uuidv7(*, client_generated: bool = False) -> ServerDefault: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · +1 more
<!-- /dorm:sig -->

Returns a native `DEFAULT uuidv7()` server default (or a client-generated UUIDv7 default when `client_generated=True`). See [Column Types & DDL](../story/04_column_types_and_ddl.md).

### `new_uuidv7` {#new_uuidv7}

<!-- dorm:sig pgdorm:new_uuidv7 -->
```python title="signature"
def new_uuidv7() -> UUID: ...
```
<!-- /dorm:sig -->

Generates a monotonic RFC 9562 UUIDv7 via stdlib `uuid.uuid7()` without a database round-trip.

### `generated` {#generated}

<!-- dorm:sig pgdorm:generated -->
```python title="signature"
def generated(
    *,
    mode: GeneratedMode = GeneratedMode.VIRTUAL,
    init: Literal[False] = False,
) -> Any: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · +2 more
<!-- /dorm:sig -->

Declares a generated column (`GENERATED ALWAYS AS (...) VIRTUAL` by default, or `STORED`), paired with a `pg.Generated(cls.<col>, <expr>)` entry inside `@classmethod def __generated__(cls)`. Excluded from `__init__` and `INSERT` payloads.

### `created_at` {#created_at}

<!-- dorm:sig pgdorm:created_at -->
```python title="signature"
def created_at(
    *, init: Literal[False] = False
) -> Any: ...
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) · +1 more
<!-- /dorm:sig -->

Opt-in creation stamp: `timestamptz NOT NULL DEFAULT now()`. PostgreSQL fills it on `INSERT`, pgdorm never writes it, and `pg.update(...).set(created_at=...)` raises `QueryBuildError`. Annotate it as `pg.Col[datetime]`; it is excluded from `__init__`. Story: [Ch. 6 · No Double Bookings](../story/06_temporal_bookings.md).

### `updated_at` {#updated_at}

<!-- dorm:sig pgdorm:updated_at -->
```python title="signature"
def updated_at(
    *, init: Literal[False] = False
) -> Any: ...
```

Used in: [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Opt-in change stamp with the same DDL as `created_at`. Every pgdorm write that changes the row re-stamps it with `now()` at a fixed final position in the `SET` list: `pg.update(...)` and `.patch(...)`, upsert `ON CONFLICT DO UPDATE`, and `MERGE ... WHEN MATCHED THEN UPDATE`. Two caveats, by design: `now()` is the **transaction** start time, and writers outside pgdorm (psql, other services) do not touch it. Use change data capture when you need a complete change history. Story: [Ch. 6 · No Double Bookings](../story/06_temporal_bookings.md).

### `Generated` {#Generated}

<!-- dorm:sig pgdorm:Generated -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Generated:
    def __init__[T: PgValue](self, col: Col[T], expr: ValueExpr[T]) -> None: ...
    col: ColBase
    expr_sql: str
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · +2 more
<!-- /dorm:sig -->

Typed binding between a `pg.generated()` column descriptor and its typed `pg.Expr[T]` expression, returned from `@classmethod def __generated__(cls) -> tuple[pg.Generated, ...]`.

### `TableConstraint` {#TableConstraint}

<!-- dorm:sig pgdorm:TableConstraint -->
```python title="signature"
type TableConstraint = (
    PrimaryKey
    | Unique
    | Index
    | Check
    | ForeignKey
    | TemporalPrimaryKey
    | TemporalUnique
    | PartitionBy
)
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · +6 more
<!-- /dorm:sig -->

Union of all table-level constraint and partitioning descriptors returned from `@classmethod def __constraints__(cls) -> tuple[pg.TableConstraint, ...]`.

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
    target: ColBase | TableRef,
    *,
    on_delete: OnDelete = OnDelete.RESTRICT,
    auto_index: bool = True,
    init: Literal[False] = False,
) -> Any: ...
```
<!-- /dorm:sig -->

Declares an `IntEnum`/`TypeTable`-backed discriminator column for Class-Table Inheritance (CTI). String discriminators are forbidden (`SchemaLintError`). See [Inheritance, Payments & Tasks](../story/07_inheritance_payments_tasks.md).

### `xmin` {#xmin}

<!-- dorm:sig pgdorm:xmin -->
```python title="signature"
def xmin(table: TableRef) -> Col[int]: ...
```

Used in: [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md)
<!-- /dorm:sig -->

Returns a typed `Col[int]` descriptor for PostgreSQL's `xmin` system column on `table`, used for optimistic concurrency control.

---

## Table Constraints & Partitioning

> [!IMPORTANT]
> **Always return constraints from `@classmethod def __constraints__(cls)`**: `pg.Unique`, `pg.Index`, `pg.Check`, `pg.ForeignKey`, `pg.PrimaryKey`, `pg.TemporalPrimaryKey`, `pg.TemporalUnique`, and `pg.PartitionBy` **must** be returned in the tuple from `@classmethod def __constraints__(cls) -> tuple[pg.TableConstraint, ...]`. Never assign them as bare class attributes on a `Table` and never define `__indexes__`.

### `PrimaryKey` {#PrimaryKey}

<!-- dorm:sig pgdorm:PrimaryKey -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class PrimaryKey(_ColRefsConstraint):
    def __init__(self, first: ColRefArg, *rest: ColRefArg) -> None: ...
```
<!-- /dorm:sig -->

Declares a composite table-level `PRIMARY KEY` inside `__constraints__`.

### `ForeignKey` {#ForeignKey}

<!-- dorm:sig pgdorm:ForeignKey -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKey:
    def __init__(
        self,
        local_refs: tuple[ColRefArg, ...],
        ref_cols: tuple[ColRefArg, ...],
        *,
        on_delete: OnDelete | SetNull,
        auto_index: bool = True,
        deferrable: bool = False,
        initially_deferred: bool = False,
        enforced: bool = True,
    ) -> None: ...
    local_refs: tuple[ColRefArg, ...]
    ref_cols: tuple[ColRefArg, ...]
    on_delete: OnDelete | SetNull
    auto_index: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True
```
<!-- /dorm:sig -->

Declares a composite or table-level `FOREIGN KEY` constraint inside `__constraints__`. Supports `deferrable=True`, `initially_deferred=True`, `SetNull(...)` partial-column nullification, and `auto_index=True`.

### `Unique` {#Unique}

<!-- dorm:sig pgdorm:Unique -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Unique(_ColRefsConstraint):
    def __init__(
        self, first: ColRefArg, *rest: ColRefArg, nulls: UniqueNulls | None = None
    ) -> None: ...
    nulls: UniqueNulls | None = None
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [2 · TypeTable vs. ENUM Evolution](../story/field_notes_type_tables_and_enums.md)
<!-- /dorm:sig -->

Declares a `UNIQUE` constraint across one or more columns. Must be returned from `@classmethod def __constraints__(cls)` (never assigned as a bare class attribute).

### `Check` {#Check}

<!-- dorm:sig pgdorm:Check -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Check:
    def __init__(self, predicate: Expr[bool], *, enforced: bool = True) -> None: ...
    expr_sql: str
    enforced: bool = True
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · +2 more
<!-- /dorm:sig -->

Declares a `CHECK (<predicate>)` constraint returned from `@classmethod def __constraints__(cls)` (never assigned as a bare class attribute). Pass a typed `pg.Expr[bool]` predicate such as `pg.Check(cls.max_weight_kg >= 500)` — raw SQL strings are rejected (use `pgm.legacy_check(...)` only when adopting brownfield schemas).

### `Index` {#Index}

<!-- dorm:sig pgdorm:Index -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Index:
    def __init__(
        self,
        first: IndexColArg,
        *rest: IndexColArg,
        unique: bool = False,
        nulls: UniqueNulls | None = None,
        where: Expr[bool] | LegacyWhere | None = None,
        using: IndexMethod = IndexMethod.BTREE,
        opclass: str | None = None,
    ) -> None: ...
    col_refs: tuple[IndexColArg, ...]
    unique: bool = False
    nulls: UniqueNulls | None = None
    where_sql: str | None = None
    using: IndexMethod = IndexMethod.BTREE
    opclass: str | None = None
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · +5 more
<!-- /dorm:sig -->

Declares a B-tree, unique, expression, GIN/GiST/BRIN/Hash, or partial (`where=...`) index returned from `@classmethod def __constraints__(cls)` (never assigned as a bare class attribute or in `__indexes__`). Pass a typed `pg.Expr[bool]` predicate to `where=...` (use `pgm.legacy_where(...)` only when adopting brownfield schemas).

### `TemporalPrimaryKey` {#TemporalPrimaryKey}

<!-- dorm:sig pgdorm:TemporalPrimaryKey -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalPrimaryKey(_ColRefsConstraint):
    def __init__(self, first: ColRefArg, *rest: ColRefArg) -> None: ...
```
<!-- /dorm:sig -->

Declares a PostgreSQL `PRIMARY KEY (..., <range_col> WITHOUT OVERLAPS)` constraint returned from `@classmethod def __constraints__(cls)`. Exempts the table from the single-column `<table_name>_id` lint rule. See [Temporal Bookings](../story/06_temporal_bookings.md).

### `TemporalUnique` {#TemporalUnique}

<!-- dorm:sig pgdorm:TemporalUnique -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class TemporalUnique(_ColRefsConstraint):
    def __init__(self, first: ColRefArg, *rest: ColRefArg) -> None: ...
```
<!-- /dorm:sig -->

Declares a PostgreSQL `UNIQUE (..., <range_col> WITHOUT OVERLAPS)` constraint returned from `@classmethod def __constraints__(cls)`.

### `PartitionBy` {#PartitionBy}

<!-- dorm:sig pgdorm:PartitionBy -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionBy:
    strategy: PartitionStrategy
    columns: tuple[str, ...]
```
<!-- /dorm:sig -->

Configures declarative PostgreSQL partitioning (`PARTITION BY RANGE | LIST | HASH (...)`) on a `Table`. See [Partitioning Door Events](../story/15_partitioning_door_events.md).

### `SetNull` {#SetNull}

<!-- dorm:sig pgdorm:SetNull -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SetNull:
    def __init__(self, *cols: ColRefArg) -> None: ...
    col_refs: tuple[ColRefArg, ...]
```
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
    def views(self) -> tuple[type[Table], ...]: ...
    @property
    def routines(self) -> tuple[RoutineSpec, ...]: ...
    def schemas(self, *, default_schema: str = "public") -> tuple[str, ...]: ...
    def register(
        self,
        *tables: AnyTable,
        views: Sequence[type[Table]] = (),
        routines: Sequence[RoutineSpec] = (),
    ) -> Self: ...
    def freeze(self) -> FrozenRegistry: ...
```

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md) · [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Mutable collector for a set of `Table` classes. Calling `.freeze()` validates schema-set uniqueness (`SchemaLintError` on duplicate physical tables, index names, `TypeTable` enum mappings, constraint names, or CTI parent collisions) and returns an immutable `FrozenRegistry`.

### `FrozenRegistry` {#FrozenRegistry}

<!-- dorm:sig pgdorm.typing:FrozenRegistry -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class FrozenRegistry:
    tables: tuple[AnyTable, ...]
    views: tuple[type[Table], ...] = ()
    routines: tuple[RoutineSpec, ...] = ()
    ir_specs: tuple[TableIrSpec, ...]
```
<!-- /dorm:sig -->

Immutable, validated snapshot of a `Registry` ready for DDL generation, migrations, and ERD rendering.

### `Create` {#Create}

<!-- dorm:sig pgdorm:Create -->
```python title="signature"
class Create[T: Table = Table](_DtoBase[T]):
    def to_dict(self) -> dict[str, PgValue]: ...
    def to_model(self, **overrides: PgValue | UnsetType) -> T: ...
    @property
    def target(self) -> type[T]: ...
```

Used in: [Ch. 18 — The Booking Desk API](../story/18_web_api_and_telemetry.md) · [Cookbook · FastAPI Nested Endpoints](../cookbook/fastapi_nested_endpoints.md)
<!-- /dorm:sig -->

Typed creation DTO for `Pool.insert(...)` and `insert(...)`, omitting server-managed and generated columns. See [Patch & Returning](../story/02_patch_and_returning.md).

### `Patch` {#Patch}

<!-- dorm:sig pgdorm:Patch -->
```python title="signature"
class Patch[T: Table = Table](_DtoBase[T]):
    @property
    def dirty_mask(self) -> int: ...
    @overload
    def set(self, column: ColBase, value: UnsetType) -> Self: ...
    @overload
    def set[V: PgValue](self, column: Col[V], value: V | UnsetType) -> Self: ...
    def get[V: PgValue](self, column: Col[V]) -> V | UnsetType: ...
    def dirty_fields(self) -> tuple[str, ...]: ...
    def to_values(self) -> dict[str, PgValue]: ...
    @property
    def target(self) -> type[T]: ...
```

Used in: [Ch. 8 — The 3 AM Task Board](../story/08_transactions_locks_queue.md) · [Ch. 18 — The Booking Desk API](../story/18_web_api_and_telemetry.md) · [Cookbook · FastAPI Nested Endpoints](../cookbook/fastapi_nested_endpoints.md) · [Cookbook · Optimistic Concurrency & Algebra](../cookbook/optimistic_concurrency_and_algebra.md) · +1 more
<!-- /dorm:sig -->

Typed partial-update DTO distinguishing omitted fields (`UNSET`) from explicit `None` (`NULL`) values. Used with `Update.patch(...)` and `Pool.update_versioned(...)`.

### `UNSET` {#UNSET}

<!-- dorm:sig pgdorm:UNSET -->
```python title="signature"
UNSET = UnsetType()
```

Used in: [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md)
<!-- /dorm:sig -->

Singleton sentinel indicating an omitted field in a `Patch` or column default.

### `UnsetType` {#UnsetType}

<!-- dorm:sig pgdorm:UnsetType -->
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
class TypeDecorator[PyT, WireT: PgValue]:
    impl: str = "text"
    def process_bind_param(self, value: PyT) -> WireT: ...
    def process_result_value(self, value: WireT) -> PyT: ...
    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType: ...
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Base class for user-defined Python-to-PostgreSQL value codecs. Subclass and attach via `Annotated[PyT, MyDecorator()]`.

### `CustomType` {#CustomType}

<!-- dorm:sig pgdorm:CustomType -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class CustomType:
    pg_type: str
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

`Annotated` metadata marker that maps a Python field to an arbitrary PostgreSQL type name (e.g., `Annotated[str, CustomType("citext")]`).

### `Int2` {#Int2}

<!-- dorm:sig pgdorm:Int2 -->
```python title="signature"
type Int2 = Annotated[int, _PgTypeHint(pg_type="int2", explicit_int_width=True)]
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [2 · TypeTable vs. ENUM Evolution](../story/field_notes_type_tables_and_enums.md)
<!-- /dorm:sig -->

Maps a Python `int` field to PostgreSQL `SMALLINT` (`int2`).

### `Int4` {#Int4}

<!-- dorm:sig pgdorm:Int4 -->
```python title="signature"
type Int4 = Annotated[int, _PgTypeHint(pg_type="int4", explicit_int_width=True)]
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md) · [2 · TypeTable vs. ENUM Evolution](../story/field_notes_type_tables_and_enums.md)
<!-- /dorm:sig -->

Maps a Python `int` field to PostgreSQL `INTEGER` (`int4`).

### `BigInt` {#BigInt}

<!-- dorm:sig pgdorm:BigInt -->
```python title="signature"
type BigInt = Annotated[int, _PgTypeHint(pg_type="int8", explicit_int_width=True)]
```
<!-- /dorm:sig -->

Maps a Python `int` field to PostgreSQL `BIGINT` (`int8`).

### `Float4` {#Float4}

<!-- dorm:sig pgdorm:Float4 -->
```python title="signature"
type Float4 = Annotated[float, _PgTypeHint(pg_type="float4")]
```
<!-- /dorm:sig -->

Maps a Python `float` field to PostgreSQL `REAL` (`float4`).

### `Numeric` {#Numeric}

<!-- dorm:sig pgdorm:Numeric -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Numeric:
    def __init__(self, precision: int, scale: int | None = None) -> None: ...
    precision: int
    scale: int | None = None
```

Used in: [Renovations Ch. 2 — Knocking Down Walls Safely](../migrations/02_online_ddl_and_hazards.md)
<!-- /dorm:sig -->

`Annotated` metadata marker for `Decimal` fields, emitting `NUMERIC(precision)` or `NUMERIC(precision, scale)`.

### `MaxLen` {#MaxLen}

<!-- dorm:sig pgdorm:MaxLen -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class MaxLen:
    def __init__(self, length: int) -> None: ...
    length: int
```
<!-- /dorm:sig -->

`Annotated` metadata marker for `str` fields, emitting `VARCHAR(length)`.

### `Timestamp` {#Timestamp}

<!-- dorm:sig pgdorm:Timestamp -->
```python title="signature"
type Timestamp = Annotated[datetime, _PgTypeHint(pg_type="timestamp")]
```
<!-- /dorm:sig -->

Maps a `datetime` field to `TIMESTAMP WITHOUT TIME ZONE` (bare `datetime` defaults to `TIMESTAMPTZ`).

### `Inet` {#Inet}

<!-- dorm:sig pgdorm:Inet -->
```python title="signature"
type Inet = IPv4Address | IPv6Address | IPv4Interface | IPv6Interface
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Type alias for PostgreSQL `INET` host/interface values (`IPv4Address | IPv6Address | IPv4Interface | IPv6Interface`). Also exported from `pgdorm.typing`.

### `Cidr` {#Cidr}

<!-- dorm:sig pgdorm:Cidr -->
```python title="signature"
type Cidr = IPv4Network | IPv6Network
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Type alias for PostgreSQL `CIDR` network blocks (`IPv4Network | IPv6Network`). Also exported from `pgdorm.typing`.

### `PgInfinity` {#PgInfinity}

<!-- dorm:sig pgdorm:PgInfinity -->
```python title="signature"
class PgInfinity(StrEnum):
    POSITIVE = "infinity"
    NEGATIVE = "-infinity"
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Lossless PostgreSQL `'infinity'` / `'-infinity'` sentinel (`POSITIVE` / `NEGATIVE`) for `DATE`, `TIMESTAMP`, `TIMESTAMPTZ`, and unbounded `Range` endpoints. Also exported from `pgdorm.enums` and `pgdorm.typing`.

### `Range` {#Range}

<!-- dorm:sig pgdorm:Range -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Range[T]:
    lower: T | None = None
    upper: T | None = None
    lower_inc: bool = True
    upper_inc: bool = False
    empty: bool = False
```

Used in: [Ch. 5 — Group Bookings & Folios](../story/05_joins_and_folios.md) · [Ch. 6 — No Double Bookings](../story/06_temporal_bookings.md) · [Ch. 7 — Payments & Chores](../story/07_inheritance_payments_tasks.md) · [Ch. 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md) · +14 more
<!-- /dorm:sig -->

Immutable representation of PostgreSQL range types (`int4range`, `int8range`, `numrange`, `daterange`, `tsrange`, `tstzrange`). See [Temporal Bookings](../story/06_temporal_bookings.md).

### `Json` {#Json}

<!-- dorm:sig pgdorm:Json -->
```python title="signature"
type Json[T] = Annotated[T, _PgTypeHint(pg_type="json")]
```
<!-- /dorm:sig -->

Maps a field (dict, list, dataclass, or Pydantic model) to PostgreSQL `JSON`. A dataclass target is validated through pydantic, so it needs the optional extra: `uv add 'pgdorm[pydantic]'`.

### `Jsonb` {#Jsonb}

<!-- dorm:sig pgdorm:Jsonb -->
```python title="signature"
type Jsonb[T] = Annotated[T, _PgTypeHint(pg_type="jsonb")]
```

Used in: [Ch. 19 — Renovating While Open](../story/19_online_migrations.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md)
<!-- /dorm:sig -->

Maps a field (dict, list, dataclass, or Pydantic model) to PostgreSQL `JSONB`. A dataclass target is validated through pydantic, so it needs the optional extra: `uv add 'pgdorm[pydantic]'`.

### `JsonValue` {#JsonValue}

<!-- dorm:sig pgdorm:JsonValue -->
```python title="signature"
type JsonValue = JsonScalar | Sequence[JsonValue] | Mapping[str, JsonValue]
```
<!-- /dorm:sig -->

Recursive type alias for any JSON-compatible value.

### `JsonObject` {#JsonObject}

<!-- dorm:sig pgdorm:JsonObject -->
```python title="signature"
type JsonObject = dict[str, JsonValue]
```
<!-- /dorm:sig -->

Type alias for a JSON object (`dict[str, JsonValue]`).

### `JsonPath` {#JsonPath}

<!-- dorm:sig pgdorm:JsonPath -->
```python title="signature"
type JsonPath = Annotated[str, _PgTypeHint(pg_type="jsonpath")]
```
<!-- /dorm:sig -->

Maps a `str` field or parameter to PostgreSQL's `jsonpath` type.

### `JsonMode` {#JsonMode}

<!-- dorm:sig pgdorm.typing:JsonMode -->
```python title="signature"
class JsonMode(StrEnum):
    CLIENT = "client"
    SERVER = "server"
```
<!-- /dorm:sig -->

Controls whether `Pool.json(...)` / `Pool.json_one(...)` serializes JSON in Rust (`"client"`, zero Python object allocation) or via PostgreSQL (`"server"`). See [Wire & JSON](../story/field_notes_wire_and_json.md).

### `TsVector` {#TsVector}

<!-- dorm:sig pgdorm:TsVector -->
```python title="signature"
type TsVector = Annotated[str, _PgTypeHint(pg_type="tsvector")]
```
<!-- /dorm:sig -->

Maps a `str` field to PostgreSQL `tsvector` for full-text search.

### `TsQuery` {#TsQuery}

<!-- dorm:sig pgdorm:TsQuery -->
```python title="signature"
type TsQuery = Annotated[str, _PgTypeHint(pg_type="tsquery")]
```
<!-- /dorm:sig -->

Maps a `str` field or parameter to PostgreSQL `tsquery`.

### `PgValue` {#PgValue}

<!-- dorm:sig pgdorm:PgValue -->
```python title="signature"
type PgValue = PgScalar | Sequence[PgValue] | Mapping[str, PgValue]
```
<!-- /dorm:sig -->

Union of all Python values accepted as bind parameters by the Rust wire encoder.

---

## ERD & Engine Introspection

### `to_svg_erd` {#to_svg_erd}

<!-- dorm:sig pgdorm:to_svg_erd -->
```python title="signature"
def to_svg_erd(*tables: AnyTable, focus: Sequence[AnyTable] = ()) -> str: ...
```

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Validates the schema set (`SchemaLintError` on collisions) and renders a deterministic SVG Entity-Relationship Diagram in Rust.

Pass `focus=(...)` to draw an *excerpt*: the focus tables in full with a highlighted border and a `NEW` tag, their direct foreign-key neighbours faded with key columns only, and every other table left out. The Renovations tutorial uses this to show each step's additions in context.

### `engine_version` {#engine_version}

<!-- dorm:sig pgdorm:engine_version -->
```python title="signature"
def engine_version() -> _FreeText: ...
```
<!-- /dorm:sig -->

Returns the compiled `pgdorm` Rust/Python package version string.

### `min_postgres_version` {#min_postgres_version}

<!-- dorm:sig pgdorm:min_postgres_version -->
```python title="signature"
def min_postgres_version() -> int: ...
```
<!-- /dorm:sig -->

Returns the minimum supported PostgreSQL `server_version_num` (see [Requirements](../guide/first-shift.md#requirements)).

## Server Defaults & Programmable Objects

### `ServerDefault` {#ServerDefault}

<!-- dorm:sig pgdorm:ServerDefault -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ServerDefault:
    sql: str | None = None
    is_identity: bool = False
    is_pk_mode: bool = False
    client_factory: Callable[[], PgValue] | None = None
```
<!-- /dorm:sig -->

Typed marker for a PostgreSQL server-side column default expression.

### `server_default` {#server_default}

<!-- dorm:sig pgdorm:server_default -->
```python title="signature"
def server_default(
    expr: str,
    *,
    client_factory: Callable[[], PgValue] | None = None,
) -> ServerDefault: ...
```
<!-- /dorm:sig -->

Construct a typed `ServerDefault` from a SQL expression or built-in server default.

### `time_ordered_bigint` {#time_ordered_bigint}

<!-- dorm:sig pgdorm:time_ordered_bigint -->
```python title="signature"
def time_ordered_bigint(
    *,
    epoch: datetime = _DEFAULT_TIME_ORDERED_EPOCH,
    random_bits: int = 13,
    client_generated: bool = False,
) -> ServerDefault: ...
```
<!-- /dorm:sig -->

Server-side time-ordered `BIGINT` primary-key generator default.

### `View` {#View}

<!-- dorm:sig pgdorm:View -->
```python title="signature"
class View(Table, abstract=True): ...
```

Used in: [Cookbook · Disputed Folio Archival](../cookbook/disputed_folio_archival.md) · [Cookbook · Rolling Blue/Green Deploy](../cookbook/rolling_blue_green_deploy.md)
<!-- /dorm:sig -->

Declarative base class for typed PostgreSQL views (`CREATE OR REPLACE VIEW`).

### `MaterializedView` {#MaterializedView}

<!-- dorm:sig pgdorm:MaterializedView -->
```python title="signature"
class MaterializedView(View, abstract=True): ...
```

Used in: [Cookbook · Disputed Folio Archival](../cookbook/disputed_folio_archival.md)
<!-- /dorm:sig -->

Declarative base class for typed PostgreSQL materialized views (`CREATE MATERIALIZED VIEW`).

### `Arg` {#Arg}

<!-- dorm:sig pgdorm:Arg -->
```python title="signature"
class Arg[T](Expr[T]):
    arg_name: str
```
<!-- /dorm:sig -->

Parameter type annotation wrapper for typed `@pg.function` SQL-standard routines.

### `function` {#function}

<!-- dorm:sig pgdorm:function -->
```python title="signature"
def function(
    *,
    schema: str = "public",
    volatility: Volatility = Volatility.VOLATILE,
    parallel: Parallel = Parallel.SAFE,
    strict: bool = False,
    comment: str | None = None,
    volatility_override: str | None = None,
    extensions: Sequence[str] = (),
) -> Callable[[Callable[..., object]], SqlFunction[object]]: ...
```
<!-- /dorm:sig -->

Decorator declaring a typed PostgreSQL SQL-standard function (`RETURN` / `BEGIN ATOMIC`).

### `Trigger` {#Trigger}

<!-- dorm:sig pgdorm:Trigger -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Trigger:
    fn: TriggerFunction[Any]  # typing-boundary: heterogeneous trigger functions on a table
    timing: TriggerTiming
    events: tuple[TriggerEvent, ...]
    for_each: TriggerLevel = TriggerLevel.ROW
    name: str = ""
    update_of: tuple[str, ...] = ()
    when: Expr[bool] | None = None
```

Used in: [Cookbook · Disputed Folio Archival](../cookbook/disputed_folio_archival.md)
<!-- /dorm:sig -->

Declarative trigger descriptor attached to a `pg.Table` via `__triggers__()`.

### `TriggerContext` {#TriggerContext}

<!-- dorm:sig pgdorm:TriggerContext -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TriggerContext[M]:
    table: AnyTable | None = None
    accessed_cols: set[str] = field(default_factory=set)
```
<!-- /dorm:sig -->

Typed context (`NEW`, `OLD`, `TG_OP`) passed to `@pg.trigger_function` bodies.

### `TriggerFunction` {#TriggerFunction}

<!-- dorm:sig pgdorm:TriggerFunction -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TriggerFunction[M]:
    name: str
    fn: Callable[[TriggerContext[M]], Body]
    schema: str | None = None
    security_definer: bool = False
    per_table_name: bool = False
```
<!-- /dorm:sig -->

Compiled PL/pgSQL trigger function descriptor.

### `trigger_function` {#trigger_function}

<!-- dorm:sig pgdorm:trigger_function -->
```python title="signature"
def trigger_function[M](
    fn: Callable[[TriggerContext[M]], Body] | None = None,
    *,
    schema: str | None = None,
    name: str | None = None,
    security_definer: bool = False,
) -> Any: ...
```
<!-- /dorm:sig -->

Decorator declaring a typed PL/pgSQL trigger function.

### `triggers` {#triggers}

<!-- dorm:sig pgdorm:triggers -->
```python title="signature"
import pgdorm.trigger._presets as triggers
```
<!-- /dorm:sig -->

Namespace of built-in trigger presets (`forbid`, `immutable_columns`, `mutable_only`, `stamp`, `write_protect_when`).

### `plpgsql` {#plpgsql}

<!-- dorm:sig pgdorm:plpgsql -->
```python title="signature"
import pgdorm.plpgsql as plpgsql  # noqa: PLR0402
```
<!-- /dorm:sig -->

Typed PL/pgSQL AST namespace (`block`, `assign`, `if_`, `raise_exception`, `return_`).

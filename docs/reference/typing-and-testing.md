# Typing & Testing Reference

Public typing primitives in `pgdorm.typing` (strictly types, protocols, and aliases — zero runtime helper functions) and zero-mock PostgreSQL 18+ test helpers in `pgdorm.testing`.

For usage guides, see [Testing Your App](../story/20_testing_your_app.md) and [Library Authors](../guide/library-authors.md).

---

## `pgdorm.typing` — Typing-Only Protocols & Aliases

These symbols are exported exclusively from `pgdorm.typing` for static type checking (`ty --error unused-ignore-comment` and `mypy --strict`) and generic library code.

### `ArrowStreamExportable` {#ArrowStreamExportable}

```python title="signature"
class ArrowStreamExportable(Protocol):
    def __arrow_c_stream__(self, requested_schema: object | None = None) -> object: ...
```

PyCapsule Arrow C Stream Interface protocol implemented by `ArrowStream` and accepted by `Pool.copy_arrow()` / `Transaction.copy_arrow()`.

### `ColBase` {#ColBase}

```python title="signature"
class ColBase:
    name: str
    pg_type: str
    nullable: bool
    owner: TableRef
```

Non-generic runtime base class of `Col[T]`, used in generic helper signatures that accept any column descriptor regardless of its Python value type.

### `CopyOnError` {#CopyOnError}

```python title="signature"
type CopyOnError = Literal["stop", "ignore"]
```

PostgreSQL 18+ `COPY ... (ON_ERROR ...)` error-handling mode.

### `DdlLockMode` {#DdlLockMode}

```python title="signature"
class DdlLockMode(IntEnum): ...
```

Lock severity level (`ACCESS_SHARE`, `SHARE_UPDATE_EXCLUSIVE`, `SHARE`, `SHARE_ROW_EXCLUSIVE`, `ACCESS_EXCLUSIVE`) attached to compiled `MigrationStep` entries.

### `DmlStatement` {#DmlStatement}

```python title="signature"
type DmlStatement = Insert[Any] | InsertMany[Any] | Update[Any] | Delete[Any] | Merge[Any]
```

Union of all write DML statement builders.

### `ExprArg` {#ExprArg}

```python title="signature"
type ExprArg = ExprBase | ColBase | ParamRefBase | PgValue | None
```

Accepted operand type for `pg.func(...)`, `pg.case(...)`, and expression operators.

### `ExprBase` {#ExprBase}

```python title="signature"
class ExprBase:
    pg_type: str | None
    alias: str | None
```

Non-generic base class of `Expr[T]` and `ValueExpr[T]`.

### `HydrationTarget` {#HydrationTarget}

```python title="signature"
type HydrationTarget = type[Table] | type[BaseModel] | type[object]
```

Target class accepted by `.into(...)` hydration helpers (slot-backed `Table`, Pydantic `BaseModel`, or dataclass).

### `JsonScalar` {#JsonScalar}

```python title="signature"
type JsonScalar = str | int | float | bool | None
```

JSON scalar leaf type used in `JsonValue` and `JsonObject`.

### `ParamRefBase` {#ParamRefBase}

```python title="signature"
class ParamRefBase:
    name: str
    pg_type: str | None
```

Base dataclass for named query parameters (`ParamRef[T]` and `UntypedParamRef`).

### `PgScalar` {#PgScalar}

```python title="signature"
type PgScalar = bool | int | float | Decimal | str | bytes | date | time | datetime | timedelta | UUID | Enum | IPv4Address | IPv6Address | IPv4Network | IPv6Network
```

Union of scalar Python types natively encoded/decoded by `pgdorm-wire`.

### `QueryRow` {#QueryRow}

```python title="signature"
type QueryRow = Table | ResultRow | tuple[object, ...] | object
```

Row shape returned by `Select[T]` and `RETURNING` projections.

### `RowLockMode` {#RowLockMode}

```python title="signature"
type RowLockMode = Literal["update", "no_key_update", "share", "key_share"]
```

Row-level locking mode accepted by `Select.for_update(...)` / `.for_share(...)` (alias for `LockMode`).

### `Statement` {#Statement}

```python title="signature"
type Statement = Select[Any] | DmlStatement
```

Union of all compilable SQL statement builders.

### `TableMeta` {#TableMeta}

```python title="signature"
class TableMeta(type): ...
```

Metaclass for `pg.Table` and `pg.TypeTable` that validates schema lint rules, generates `__slots__`, and builds `Col` descriptors.

### `TableRef` {#TableRef}

```python title="signature"
class TableRef(Protocol):
    __pg_table__: str
    __pg_schema__: str | None
```

Structural protocol satisfied by `Table` subclasses and `TableAlias` references.

### `UntypedParamRef` {#UntypedParamRef}

```python title="signature"
class UntypedParamRef(ParamRefBase):
    name: str
    pg_type: str | None
```

Parameter reference created by `pg.param("name")` without an explicit Python type argument.

### `ValueExpr` {#ValueExpr}

```python title="signature"
class ValueExpr[T](ExprBase): ...
```

Typed value expression protocol/base shared by `Col[T]` and `Expr[T]`.

### Re-exported Symbols in `pgdorm.typing`

All remaining symbols in `pgdorm.typing.__all__` are direct re-exports of public types from `pgdorm` (documented in [Models & Types](models-and-types.md), [Queries & DML](queries-and-dml.md), [Expressions & Functions](expressions-and-functions.md), and [Runtime & Pool](runtime-and-pool.md)) and `pgdorm.migrate` (documented in [Migrations & Assimilation](migrations-and-assimilation.md)).

---

## `pgdorm.testing` — Zero-Mock Test Helpers

`pgdorm` enforces a zero-mock testing pyramid against live PostgreSQL 18+. Import these helpers from `pgdorm.testing` (`testcontainers` is lazily imported via PEP 810).

### `PG18_IMAGE` {#PG18_IMAGE}

```python title="signature"
PG18_IMAGE: str = "postgres:18-alpine"
```

Default Docker image tag used by `postgres_container(...)`.

### `PgContainerInfo` {#PgContainerInfo}

```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PgContainerInfo:
    major_version: int
    host: str
    port: int
    user: str
    password: str
    database: str
    pgbouncer: bool = False
    container_id: str | None = None
    dsn_override: str | None = None
    pool_mode_override: PoolMode | None = None
    @property
    def dsn(self) -> str: ...
    @property
    def pool_mode(self) -> PoolMode: ...
    @property
    def is_external(self) -> bool: ...
```

Immutable connection metadata for a running PostgreSQL test container or external `--dsn` override.

### `SnapshotValue` {#SnapshotValue}

```python title="signature"
type SnapshotValue = Table | Trace | ExplainPlan | PgValue | Sequence[SnapshotValue]
```

Recursive type of values formatted by the `pgdorm` Syrupy snapshot serializer.

### `TestDB` {#TestDB}

```python title="signature"
class TestDB(Pool):
    schema: str
    def __init__(self, pool: Pool, schema: str) -> None: ...
```

Test-scoped `Pool` subclass pinned to an isolated PostgreSQL schema (`search_path=schema`).

### `assert_compiles` {#assert_compiles}

```python title="signature"
def assert_compiles(
    stmt: Executable[object],
    expected_sql: str,
    *,
    param_types: Sequence[str] | None = None,
    search_path: str | None = None,
    cacheable: bool | None = None,
    requires_pg19: bool | None = None,
) -> CompiledQuery: ...
```

Compile `stmt` without a database connection and assert exact canonical SQL plus optional `param_types`, `cacheable`, and `requires_pg19` metadata.

### `compile_query` {#compile_query}

```python title="signature"
def compile_query(
    stmt: Executable[object],
    *,
    search_path: str | None = None,
) -> CompiledQuery: ...
```

Re-export of `pgdorm.compile` for pure-unit compilation tests.

### `make_syrupy_extension` {#make_syrupy_extension}

```python title="signature"
def make_syrupy_extension() -> type[object]: ...
```

Build a `syrupy` `AmberSnapshotExtension` subclass that deterministically serializes `Table`, `Range`, `Enum`, `UUID`, `datetime`, `ExplainPlan`, and `Trace` values and strips ephemeral schema prefixes.

### `normalize_sql_for_docs` {#normalize_sql_for_docs}

```python title="signature"
def normalize_sql_for_docs(sql: str) -> str: ...
```

Strip ephemeral per-test schema prefixes (`"t_<hex>".` and `"dorm_ro_...".`) from compiled SQL for stable snapshots and documentation.

### `postgres_container` {#postgres_container}

```python title="signature"
def postgres_container(
    *,
    image: str = PG18_IMAGE,
    username: str = "postgres",
    password: str = "pgdorm_test_password",
    dbname: str = "pgdorm",
    command: str | None = None,
) -> PostgresContainer: ...
```

Construct a configured `testcontainers` PostgreSQL container (`driver=None`, defaulting to `PG18_IMAGE`).

### `write_or_check_readme` {#write_or_check_readme}

```python title="signature"
def write_or_check_readme(
    readme_path: Path,
    content: str,
    *,
    update: bool,
    check: bool,
) -> None: ...
```

Write a generated README when `update=True` (`--update-readmes`) or assert zero drift when `check=True` (`--check-readmes`).

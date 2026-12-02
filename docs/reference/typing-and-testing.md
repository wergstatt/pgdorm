# Typing & Testing Reference

Public typing primitives in `pgdorm.typing` (strictly types, protocols, and aliases — zero runtime helper functions) and zero-mock PostgreSQL 18+ test helpers in `pgdorm.testing`.

For usage guides, see [Testing Your App](../story/20_testing_your_app.md) and [Library Authors](../guide/library-authors.md).

---

## `pgdorm.typing` — Typing-Only Protocols & Aliases

These symbols are exported exclusively from `pgdorm.typing` for static type checking (`ty --error unused-ignore-comment` and `mypy --strict`) and generic library code.

### `ArrowStreamExportable` {#ArrowStreamExportable}

<!-- dorm:sig pgdorm.typing:ArrowStreamExportable -->
```python title="signature"
class ArrowStreamExportable(Protocol):
    def __arrow_c_stream__(self, requested_schema: object | None = None) -> object: ...
```
<!-- /dorm:sig -->

PyCapsule Arrow C Stream Interface protocol implemented by `ArrowStream` and accepted by `Pool.copy_arrow()` / `Transaction.copy_arrow()`.

### `ColBase` {#ColBase}

<!-- dorm:sig pgdorm.typing:ColBase -->
```python title="signature"
class ColBase:
    @property
    def qualifier(self) -> str: ...
    @overload
    def cast[R: PgValue](self, pg_type: str, *, returns: type[R]) -> Expr[R]: ...
    @overload
    def cast(self, pg_type: str, *, returns: None = None) -> Expr[PgValue]: ...
    def asc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec: ...
    def desc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec: ...
```
<!-- /dorm:sig -->

Non-generic runtime base class of `Col[T]`, used in generic helper signatures that accept any column descriptor regardless of its Python value type.

### `CopyOnError` {#CopyOnError}

<!-- dorm:sig pgdorm.typing:CopyOnError -->
```python title="signature"
type CopyOnError = Literal["stop", "ignore", "set_null"]
```
<!-- /dorm:sig -->

PostgreSQL 18+ `COPY ... (ON_ERROR ...)` error-handling mode.

### `DdlLockMode` {#DdlLockMode}

<!-- dorm:sig pgdorm.typing:DdlLockMode -->
```python title="signature"
class LockMode(IntEnum):
    NONE = 1
    SHARE_UPDATE_EXCLUSIVE = 2
    SHARE = 3
    SHARE_ROW_EXCLUSIVE = 4
    ACCESS_EXCLUSIVE = 5
```
<!-- /dorm:sig -->

Lock severity level (`ACCESS_SHARE`, `SHARE_UPDATE_EXCLUSIVE`, `SHARE`, `SHARE_ROW_EXCLUSIVE`, `ACCESS_EXCLUSIVE`) attached to compiled `MigrationStep` entries.

### `DmlStatement` {#DmlStatement}

<!-- dorm:sig pgdorm.typing:DmlStatement -->
```python title="signature"
type DmlStatement[T: Table = Table, S: Table = Table] = (
    Insert[T]
    | InsertFromSelect[T]
    | InsertMany[T]
    | InsertSubtype[T]
    | Update[T]
    | Delete[T]
    | Merge[T, S]
)
```
<!-- /dorm:sig -->

Union of all write DML statement builders.

### `ExprArg` {#ExprArg}

<!-- dorm:sig pgdorm.typing:ExprArg -->
```python title="signature"
type ExprArg = ExprBase | _ToRustValue | ParamRefBase | PgValue
```
<!-- /dorm:sig -->

Accepted operand type for `pg.func(...)`, `pg.case(...)`, and expression operators.

### `ExprBase` {#ExprBase}

<!-- dorm:sig pgdorm.typing:ExprBase -->
```python title="signature"
class ExprBase:
    def asc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec: ...
    def desc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec: ...
    @overload
    def cast[R: PgValue](self, pg_type: str, *, returns: type[R]) -> Expr[R]: ...
    @overload
    def cast(self, pg_type: str, *, returns: None = None) -> Expr[PgValue]: ...
```
<!-- /dorm:sig -->

Non-generic base class of `Expr[T]` and `ValueExpr[T]`.

### `HydrationTarget` {#HydrationTarget}

<!-- dorm:sig pgdorm.typing:HydrationTarget -->
```python title="signature"
type HydrationTarget = type[object] | None
```
<!-- /dorm:sig -->

Target class accepted by `.into(...)` hydration helpers (slot-backed `Table`, Pydantic `BaseModel`, or dataclass).

### `JsonScalar` {#JsonScalar}

<!-- dorm:sig pgdorm.typing:JsonScalar -->
```python title="signature"
type JsonScalar = bool | int | float | str | None
```
<!-- /dorm:sig -->

JSON scalar leaf type used in `JsonValue` and `JsonObject`.

### `ParamRefBase` {#ParamRefBase}

<!-- dorm:sig pgdorm.typing:ParamRefBase -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ParamRefBase:
    name: str
    pg_type: str | None = None
```
<!-- /dorm:sig -->

Base dataclass for named query parameters (`ParamRef[T]` and `UntypedParamRef`).

### `PgScalar` {#PgScalar}

<!-- dorm:sig pgdorm.typing:PgScalar -->
```python title="signature"
type PgScalar = (
    bool
    | int
    | float
    | str
    | bytes
    | bytearray
    | UUID
    | date
    | time
    | datetime
    | timedelta
    | Decimal
    | IPv4Address
    | IPv6Address
    | IPv4Interface
    | IPv6Interface
    | Enum
    | _RangeLike
    | _ModelDumpable
    | _DataclassLike
    | None
)
```
<!-- /dorm:sig -->

Union of scalar Python types natively encoded/decoded by `pgdorm-wire`.

### `QueryRow` {#QueryRow}

<!-- dorm:sig pgdorm.typing:QueryRow -->
```python title="signature"
type QueryRow = Table | ResultRow
```
<!-- /dorm:sig -->

Row shape returned by `Select[T]` and `RETURNING` projections.

### `RowLockMode` {#RowLockMode}

<!-- dorm:sig pgdorm.typing:RowLockMode -->
```python title="signature"
type LockMode = Literal["update", "no_key_update", "share", "key_share"]
```
<!-- /dorm:sig -->

Row-level locking mode accepted by `Select.for_update(...)` / `.for_share(...)` (alias for `LockMode`).

### `Statement` {#Statement}

<!-- dorm:sig pgdorm.typing:Statement -->
```python title="signature"
type Statement[T: Table = Table, S: Table = Table, RetT = T] = Select[RetT] | DmlStatement[T, S]
```
<!-- /dorm:sig -->

Union of all compilable SQL statement builders.

### `TableMeta` {#TableMeta}

<!-- dorm:sig pgdorm.typing:TableMeta -->
```python title="signature"
class TableMeta(type): ...
```
<!-- /dorm:sig -->

Metaclass for `pg.Table` and `pg.TypeTable` that validates schema lint rules, generates `__slots__`, and builds `Col` descriptors.

### `TableRef` {#TableRef}

<!-- dorm:sig pgdorm.typing:TableRef -->
```python title="signature"
class TableRef(Protocol):
    @property
    @property
    def __name__(self) -> str: ...
    @property
    def __pg_table__(self) -> str: ...
    @property
    def __pg_schema__(self) -> str | None: ...
```
<!-- /dorm:sig -->

Structural protocol satisfied by `Table` subclasses and `TableAlias` references.

### `UntypedParamRef` {#UntypedParamRef}

<!-- dorm:sig pgdorm.typing:UntypedParamRef -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class UntypedParamRef(ParamRefBase): ...
```
<!-- /dorm:sig -->

Parameter reference created by `pg.param("name")` without an explicit Python type argument.

### `ValueExpr` {#ValueExpr}

<!-- dorm:sig pgdorm.typing:ValueExpr -->
```python title="signature"
class ValueExpr[T]: ...
```
<!-- /dorm:sig -->

Typed value expression protocol/base shared by `Col[T]` and `Expr[T]`.

### Re-exported Symbols in `pgdorm.typing`

All remaining symbols in `pgdorm.typing.__all__` are direct re-exports of public types from `pgdorm` (documented in [Models & Types](models-and-types.md), [Queries & DML](queries-and-dml.md), [Expressions & Functions](expressions-and-functions.md), and [Runtime & Pool](runtime-and-pool.md)) and `pgdorm.migrate` (documented in [Migrations & Assimilation](migrations-and-assimilation.md)).

---

## `pgdorm.testing` — Zero-Mock Test Helpers

`pgdorm` enforces a zero-mock testing pyramid against live PostgreSQL 18+. Import these helpers from `pgdorm.testing` (`testcontainers` is lazily imported via PEP 810).

### `PG18_IMAGE` {#PG18_IMAGE}

<!-- dorm:sig pgdorm.testing:PG18_IMAGE -->
```python title="signature"
PG18_IMAGE = "postgres:18-alpine"
```
<!-- /dorm:sig -->

Default Docker image tag used by `postgres_container(...)`.

### `PgContainerInfo` {#PgContainerInfo}

<!-- dorm:sig pgdorm.testing:PgContainerInfo -->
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
```
<!-- /dorm:sig -->

Immutable connection metadata for a running PostgreSQL test container or external `--dsn` override.

### `SnapshotValue` {#SnapshotValue}

<!-- dorm:sig pgdorm.testing:SnapshotValue -->
```python title="signature"
type SnapshotValue = _SnapshotAtom | Sequence[SnapshotValue]
```
<!-- /dorm:sig -->

Recursive type of values formatted by the `pgdorm` Syrupy snapshot serializer.

### `TestDB` {#TestDB}

<!-- dorm:sig pgdorm.testing:TestDB -->
```python title="signature"
class TestDB(Pool): ...
```
<!-- /dorm:sig -->

Test-scoped `Pool` subclass pinned to an isolated PostgreSQL schema (`search_path=schema`).

### `assert_compiles` {#assert_compiles}

<!-- dorm:sig pgdorm.testing:assert_compiles -->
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
<!-- /dorm:sig -->

Compile `stmt` without a database connection and assert exact canonical SQL plus optional `param_types`, `cacheable`, and `requires_pg19` metadata.

### `compile_query` {#compile_query}

<!-- dorm:sig pgdorm.testing:compile_query -->
```python title="signature"
def compile(
    stmt: Executable[object],
    *,
    search_path: str | None = None,
) -> CompiledQuery: ...
```
<!-- /dorm:sig -->

Re-export of `pgdorm.compile` for pure-unit compilation tests.

### `make_syrupy_extension` {#make_syrupy_extension}

<!-- dorm:sig pgdorm.testing:make_syrupy_extension -->
```python title="signature"
def make_syrupy_extension() -> type[_SnapshotExtensionProto]: ...
```
<!-- /dorm:sig -->

Build a `syrupy` `AmberSnapshotExtension` subclass that deterministically serializes `Table`, `Range`, `Enum`, `UUID`, `datetime`, `ExplainPlan`, and `Trace` values and strips ephemeral schema prefixes.

### `normalize_sql_for_docs` {#normalize_sql_for_docs}

<!-- dorm:sig pgdorm.testing:normalize_sql_for_docs -->
```python title="signature"
def normalize_sql_for_docs(sql: str) -> str: ...
```
<!-- /dorm:sig -->

Strip ephemeral per-test schema prefixes (`"t_<hex>".` and `"dorm_ro_...".`) from compiled SQL for stable snapshots and documentation.

### `postgres_container` {#postgres_container}

<!-- dorm:sig pgdorm.testing:postgres_container -->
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
<!-- /dorm:sig -->

Construct a configured `testcontainers` PostgreSQL container (`driver=None`, defaulting to `PG18_IMAGE`).

### `write_or_check_readme` {#write_or_check_readme}

<!-- dorm:sig pgdorm.testing:write_or_check_readme -->
```python title="signature"
def write_or_check_readme(readme_path: Path, content: str, *, update: bool, check: bool) -> None: ...
```
<!-- /dorm:sig -->

Write a generated README when `update=True` (`--update-readmes`) or assert zero drift when `check=True` (`--check-readmes`).

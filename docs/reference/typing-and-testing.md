# Typing & Testing Reference

Public typing primitives in `pgdorm.typing` (strictly types, protocols, and aliases — zero runtime helper functions) and zero-mock PostgreSQL test helpers in `pgdorm.testing`.

For usage guides, see [Testing Your App](../story/20_testing_your_app.md) and [Library Authors](../guide/library-authors.md).

---

## `pgdorm.typing` — Typing-Only Protocols & Aliases

These symbols are exported exclusively from `pgdorm.typing` for static type checking and generic library code.

### `ArrowStreamExportable` {#ArrowStreamExportable}

<!-- dorm:sig pgdorm.typing:ArrowStreamExportable -->
```python title="signature"
class ArrowStreamExportable(Protocol):
    def __arrow_c_stream__(self, requested_schema: object | None = None) -> object: ...
```
<!-- /dorm:sig -->

PyCapsule Arrow C Stream Interface protocol implemented by `ArrowStream` and accepted by `Pool.copy_from_arrow()` / `Transaction.copy_from_arrow()`.

### `ColBase` {#ColBase}

<!-- dorm:sig pgdorm.typing:ColBase -->
```python title="signature"
class ColBase:
    @property
    def qualifier(self) -> str: ...
    def asc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec: ...
    def desc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec: ...
```
<!-- /dorm:sig -->

Non-generic runtime base class of `Col[T]`, used in generic helper signatures that accept any column descriptor regardless of its Python value type.

### `CopyOnError` {#CopyOnError}

<!-- dorm:sig pgdorm.typing:CopyOnError -->
```python title="signature"
class CopyOnError(StrEnum): ...
```
<!-- /dorm:sig -->

`COPY ... (ON_ERROR ...)` error-handling mode.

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

### `LockPolicy` {#LockPolicy}

<!-- dorm:sig pgdorm.typing:LockPolicy -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class LockPolicy:
    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3
    lock_retry_delay: float = 0.2
    lease_seconds: int = 300
```
<!-- /dorm:sig -->

Lock timeout, retry, and lease policy passed to `sync_schema` and `upgrade_schema`.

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

### `Generated` {#Generated}

<!-- dorm:sig pgdorm.typing:Generated -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Generated:
    def __init__[T: PgValue](self, col: Col[T], expr: ValueExpr[T]) -> None: ...
    col: ColBase
    expr_sql: str
```
<!-- /dorm:sig -->

Typed binding returned from `@classmethod def __generated__(cls) -> tuple[Generated, ...]`.

### `TableConstraint` {#TableConstraint}

<!-- dorm:sig pgdorm.typing:TableConstraint -->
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
<!-- /dorm:sig -->

Union of all table-level constraint and partitioning descriptors returned from `@classmethod def __constraints__(cls) -> tuple[TableConstraint, ...]`.

### `UnnestSource` {#UnnestSource}

<!-- dorm:sig pgdorm.typing:UnnestSource -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class UnnestSource:
    alias: str = "u"
    columns: tuple[str, ...]
    column_types: tuple[RustPgType, ...]
    column_arrays: tuple[tuple[PgValue, ...], ...]
```
<!-- /dorm:sig -->

Typed inline `unnest($1::T[], ...) WITH ORDINALITY` table source returned by `pg.unnest(...)`, exposing `.as_(alias)`, `.col(name, py_type)`, `.ord`, and column attribute access.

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
    bool | int | float | str | bytes | bytearray | UUID | date | time | datetime | timedelta
    | Decimal | IPv4Address | IPv6Address | IPv4Interface | IPv6Interface
    | IPv4Network | IPv6Network | PgInfinity | Enum
    | _RangeLike | _ModelDumpable | _DataclassLike | None
)
```
<!-- /dorm:sig -->

Union of scalar Python types natively encoded/decoded by `pgdorm-wire`.

### `QueryRow` {#QueryRow}

<!-- dorm:sig pgdorm.typing:QueryRow -->
```python title="signature"
type QueryRow = Table | TypeTable | ResultRow
```
<!-- /dorm:sig -->

Row shape returned by `Select[T]` and `RETURNING` projections.

### `RowLockMode` {#RowLockMode}

<!-- dorm:sig pgdorm.typing:RowLockMode -->
```python title="signature"
class RowLockMode(StrEnum):
    UPDATE = "update"
    NO_KEY_UPDATE = "no_key_update"
    SHARE = "share"
    KEY_SHARE = "key_share"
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

All remaining symbols in `pgdorm.typing.__all__` are direct re-exports of public types from `pgdorm` (documented in [Models & Types](models-and-types.md), [Queries & DML](queries-and-dml.md), [Expressions & Functions](expressions-and-functions.md), and [Runtime & Pool](runtime-and-pool.md)) and `pgdorm.migrate` (documented in [Migrations: Runner](migrations-runner.md), [Snapshots & Diff](migrations-snapshots-and-diff.md), [Operations](migrations-ops.md), and [Assimilation](migrations-assimilation.md)).

---

## `pgdorm.testing` — Zero-Mock Test Helpers

`pgdorm` enforces a zero-mock testing pyramid against live PostgreSQL. Import these helpers from `pgdorm.testing` (`testcontainers` is lazily imported via PEP 810).

### `PG18_IMAGE` {#PG18_IMAGE}

<!-- dorm:sig pgdorm.testing:PG18_IMAGE -->
```python title="signature"
PG18_IMAGE = "postgres:18-alpine"
```

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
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
    pool_mode_override: pgdorm.enums.PoolMode | None = None
    admin_dsn: str | None = None
```
<!-- /dorm:sig -->

Immutable connection metadata for a running PostgreSQL test container or external `--dsn` override.

### `ProxyStats` {#ProxyStats}

<!-- dorm:sig pgdorm.testing:ProxyStats -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ProxyStats:
    connections_accepted: int = 0
    connections_active: int = 0
    queries_observed: int = 0
    queries_probed: int = 0
    queries_skipped: int = 0
    ddl_statements_seen: int = 0
    ddl_refreshes: int = 0
    copy_out_unwrapped: int = 0
    copy_in_passthrough: int = 0
    excluded_catalog_queries: int = 0
    probe_errors: int = 0
```

Used in: [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Live connection and query coverage counters returned by `SqlCoverageProxy.stats()`. See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

### `SnapshotValue` {#SnapshotValue}

<!-- dorm:sig pgdorm.testing:SnapshotValue -->
```python title="signature"
type SnapshotValue = _SnapshotAtom | Sequence[SnapshotValue]
```
<!-- /dorm:sig -->

Recursive type of values formatted by the `pgdorm` Syrupy snapshot serializer.

### `SqlBranch` {#SqlBranch}

<!-- dorm:sig pgdorm.testing:SqlBranch -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SqlBranch:
    branch_id: str
    kind: SqlBranchKind
    outcome: str
    sql_fragment: str
    description: str
    decision_id: int = 0
```

Used in: [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Immutable specification of a single static SQL AST branch outcome (`branch_id`, `kind`, `outcome`, `sql_fragment`, `description`, `decision_id`). See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

### `SqlCallsite` {#SqlCallsite}

<!-- dorm:sig pgdorm.testing:SqlCallsite -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCallsite:
    file: str
    line: int
    function: str
    is_definition: bool = False
```

Used in: [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Python source location (`file`, `line`, `function`, `is_definition`) where a profiled SQL statement was built or executed. See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

### `SqlCoverageProxy` {#SqlCoverageProxy}

<!-- dorm:sig pgdorm.testing:SqlCoverageProxy -->
```python title="signature"
class SqlCoverageProxy:
    async def start(self) -> Self: ...
    async def close(self) -> None: ...
    @property
    def listen_host(self) -> str: ...
    @property
    def listen_port(self) -> int: ...
    @property
    def dsn(self) -> str: ...
    async def refresh_catalog(self) -> None: ...
    def reset(self) -> None: ...
    def stats(self) -> ProxyStats: ...
    def report(
        self,
        *,
        callsite_resolver: CallsiteResolver | None = None,
    ) -> SqlCoverageReport: ...
    @staticmethod
    def build_child_env(
        upstream_dsn: str,
        proxy_host: str,
        proxy_port: int,
        proxy_dsn: str,
        dsn_envs: Sequence[str],
    ) -> dict[str, str]: ...
    @staticmethod
    def extract_comment_callsites(
        raw_sql: str | None,
        canonical_sql: str,
    ) -> tuple[SqlCallsite, ...]: ...
```

Used in: [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Loopback PostgreSQL v3 wire proxy that collects structural SQL AST branch coverage across any PostgreSQL client, exposing `start()`, `close()`, `dsn`, `stats()`, `report()`, `reset()`, and `refresh_catalog()`. See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

### `SqlCoverageRecorder` {#SqlCoverageRecorder}

<!-- dorm:sig pgdorm.testing:SqlCoverageRecorder -->
```python title="signature"
class SqlCoverageRecorder:
    def install_session(self) -> None: ...
    def uninstall_session(self) -> None: ...
    def reset(self) -> None: ...
    def report(self) -> SqlCoverageReport: ...
```

Used in: [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Zero-overhead-when-off collector for structural SQL AST branch coverage, usable as a context manager (`sql_coverage()`) or via the pytest `sql_cov` fixture. See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

### `SqlCoverageReport` {#SqlCoverageReport}

<!-- dorm:sig pgdorm.testing:SqlCoverageReport -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCoverageReport:
    queries: tuple[SqlQueryCoverage, ...] = ()
    root: str | None = None
```

Used in: [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Immutable merged SQL branch coverage report supporting `format_term()`, `to_json()`, `from_json()`, `to_lcov()`, `to_cobertura()`, `to_codequality()`, `merge()`, `merge_json_files()`, and `assert_min_coverage()`. See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

### `make_db_fixtures` {#make_db_fixtures}

<!-- dorm:sig pgdorm.testing:make_db_fixtures -->
```python title="signature"
def make_db_fixtures(
    tables: _SchemaInput = (),
    *,
    setup: _SetupCallback | None = None,
    image: str = PG18_IMAGE,
    command: str | None = None,
    dsn: str | None = None,
    pool_mode: pgdorm.enums.PoolMode = pgdorm.enums.PoolMode.DIRECT,
    max_size: int = 4,
    keep_on_failure: bool = False,
) -> dict[str, object]: ...
```

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

3-line `conftest.py` helper returning xdist-safe `pg_dsn`, `pg_template`, and per-test `db` pytest fixtures for a `pg.Registry` or table sequence.

### `SqlBranchDelta` {#SqlBranchDelta}

<!-- dorm:sig pgdorm.typing:SqlBranchDelta -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SqlBranchDelta:
    shape_hash: str
    sql: str
    op_tag: str | None
    callsites: tuple[SqlCallsite, ...]
    branch: SqlBranch
```
<!-- /dorm:sig -->

Single branch coverage transition (`regressed`, `improved`, `added`, or `removed`) returned by `SqlCoverageReport.diff(...)`.

### `SqlCoverageDiff` {#SqlCoverageDiff}

<!-- dorm:sig pgdorm.typing:SqlCoverageDiff -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCoverageDiff:
    baseline_pct: float
    current_pct: float
    delta_pct: float
    baseline_covered: int
    baseline_total: int
    current_covered: int
    current_total: int
    newly_covered: tuple[SqlBranchDelta, ...] = ()
    regressed: tuple[SqlBranchDelta, ...] = ()
    new_queries: tuple[SqlQueryCoverage, ...] = ()
    removed_queries: tuple[SqlQueryCoverage, ...] = ()
    new_unprobeable: tuple[SqlQueryCoverage, ...] = ()
    new_probe_errors: tuple[SqlQueryCoverage, ...] = ()
    root: str | None = None
```
<!-- /dorm:sig -->

Structured diff between a baseline and current `SqlCoverageReport`, backing `--pgdorm-sql-cov-baseline` and `--pgdorm-sql-cov-fail-on-regression`.

### `SqlQueryCoverage` {#SqlQueryCoverage}

<!-- dorm:sig pgdorm.testing:SqlQueryCoverage -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SqlQueryCoverage:
    shape_hash: str
    sql: str
    op_tag: str | None = None
    callsites: tuple[SqlCallsite, ...] = ()
    branches: tuple[SqlBranch, ...] = ()
    hit_mask: int = 0
    hit_counts: tuple[int, ...] = ()
    executions: int = 0
    unprobeable_reason: str | None = None
    unprobeable_ack_reason: str | None = None
    probe_errors: tuple[str, ...] = ()
    probe_sql: str | None = None
    probe_timing: str | None = None
```

Used in: [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Per-query (`shape_hash`) SQL AST branch coverage snapshot holding static branches, arbitrary-precision `hit_mask`, per-branch `hit_counts`, callsites, `unprobeable_reason`, `unprobeable_ack_reason` (set via `.allow_unprobeable(reason=...)`), `probe_errors`, and optional opt-in `probe_sql`/`probe_timing`. See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

### `TemplateDatabase` {#TemplateDatabase}

<!-- dorm:sig pgdorm.testing:TemplateDatabase -->
```python title="signature"
class TemplateDatabase:
    @property
    def name(self) -> str | None: ...
    async def clone(
        self,
        *,
        max_size: int = 4,
        keep_on_failure: bool = False,
        check_leaks: bool = True,
        strict_leaks: bool = False,
    ) -> AsyncGenerator[TestDB]: ...
```

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Session-scoped async context manager that creates a dedicated template database, runs `tables` (`create_all`) and `setup(pool)` once, and exposes `async with tpl.clone() as db:` to provision fast per-test isolated `TestDB` clones over native wire DDL (`CREATE DATABASE ... TEMPLATE ...`) with automatic per-test schema fallback on `InsufficientPrivilegeError` (`42501`) and teardown connection-leak checks (`check_leaks`, `strict_leaks`, `keep_on_failure`).

### `TestDB` {#TestDB}

<!-- dorm:sig pgdorm.testing:TestDB -->
```python title="signature"
class TestDB(Pool): ...
```

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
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

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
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

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Re-export of `pgdorm.compile` for pure-unit compilation tests.

### `make_syrupy_extension` {#make_syrupy_extension}

<!-- dorm:sig pgdorm.testing:make_syrupy_extension -->
```python title="signature"
def make_syrupy_extension() -> type[_SnapshotExtensionProto]: ...
```

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Build a `syrupy` `AmberSnapshotExtension` subclass that deterministically serializes `Table`, `Range`, `Enum`, `UUID`, `datetime`, `ExplainPlan`, and `Trace` values and strips ephemeral schema prefixes.

### `normalize_sql_for_docs` {#normalize_sql_for_docs}

<!-- dorm:sig pgdorm.testing:normalize_sql_for_docs -->
```python title="signature"
def normalize_sql_for_docs(sql: str) -> str: ...
```

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Strip ephemeral per-test schema prefixes (`"t_<hex>".` and `"dorm_ro_...".`) from compiled SQL for stable snapshots and documentation.

### `postgres_container` {#postgres_container}

<!-- dorm:sig pgdorm.testing:postgres_container -->
```python title="signature"
def postgres_container(
    *,
    image: str = PG18_IMAGE,
    username: str = "postgres",
    password: str = "pgdorm_test_password",  # noqa: S107 — local testcontainer default
    dbname: str = "pgdorm",
    command: str | None = None,
) -> PostgresContainer: ...
```

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Construct a configured `testcontainers` PostgreSQL container (`driver=None`, defaulting to `PG18_IMAGE`).

### `inspect_coverage` {#inspect_coverage}

<!-- dorm:sig pgdorm.testing:inspect_coverage -->
```python title="signature"
def inspect_coverage(
    stmt: Executable[object] | PreparedQuery[object],
    *,
    search_path: str | None = None,
) -> SqlQueryCoverage: ...
```

Used in: [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Re-export of [`pgdorm.inspect_coverage`](queries-and-dml.md#inspect_coverage) for zero-Docker static SQL branch coverage inspection in unit tests. Verifies whether a query falls into the coverage-verifiable arm (backed by the 562 `pg_proc`-verified PostgreSQL built-in catalog) or requires refactoring / `.allow_unprobeable(reason=...)` under `--pgdorm-sql-cov-fail-on-unprobeable`.

### `isolated_db` {#isolated_db}

<!-- dorm:sig pgdorm.testing:isolated_db -->
```python title="signature"
async def isolated_db(
    dsn: str,
    *,
    tables: _SchemaInput = (),
    setup: _SetupCallback | None = None,
    template: str | None = None,
    max_size: int = 4,
    pool_mode: pgdorm.enums.PoolMode = pgdorm.enums.PoolMode.DIRECT,
    keep_on_failure: bool = False,
    check_leaks: bool = True,
) -> AsyncGenerator[TestDB]: ...
```

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Per-test async context manager that provisions an isolated `TestDB` database (optionally from `template=`, with automatic schema fallback when `CREATE DATABASE` is restricted), runs `tables`/`setup`, checks for leaked connections on exit (`check_leaks=True`), and tears down the database unless `keep_on_failure=True`.

### `reset_tables` {#reset_tables}

<!-- dorm:sig pgdorm.testing:reset_tables -->
```python title="signature"
async def reset_tables(
    pool: Pool,
    *tables: AnyTable,
    exclude: Sequence[AnyTable] = (),
) -> list[str]: ...
```

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Delete all rows from `tables` in reverse foreign-key and CTI dependency order inside a single 1-RTT transaction pipeline (skipping `View`, `TypeTable`, `read_only=True`, and `exclude=` tables, and nulling nullable self-FKs first). Returns the list of cleared table names.

### `sql_coverage` {#sql_coverage}

<!-- dorm:sig pgdorm.testing:sql_coverage -->
```python title="signature"
def sql_coverage(
    *,
    sources: Sequence[str] = (),
    include_internal: bool = False,
) -> Generator[SqlCoverageRecorder]: ...
```

Used in: [Ch. 20 — Moby's Test Lab](../story/20_testing_your_app.md) · [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Context manager that activates structural SQL AST branch coverage for queries executed inside the block, optionally filtered by `sources` or including internal ORM queries (`include_internal=True`). See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

---

## `pgdorm.enums` — Strict `StrEnum` Option Namespace

All discrete ORM choices live under `pg.enums` (`pgdorm.enums`) and are re-exported from `pgdorm.typing`. Bare string literals are rejected both statically and at runtime.

### `enums` {#enums}

<!-- dorm:sig pgdorm:enums -->
```python title="signature"
import pgdorm.enums as enums  # noqa: PLR0402
```

Used in: [Ch. 8 — The 3 AM Task Board](../story/08_transactions_locks_queue.md) · [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md) · [Ch. 16 — The Polar Bears Arrive](../story/16_arrow_polars_analytics.md) · +19 more
<!-- /dorm:sig -->

Submodule namespace exposing all strict ORM `StrEnum` option types (`pg.enums.OnDelete.CASCADE`, `pg.enums.PoolMode.TRANSACTION`, `pg.enums.IsolationLevel.SERIALIZABLE`, etc.).

### `ExtractField` {#ExtractField}

<!-- dorm:sig pgdorm.typing:ExtractField -->
```python title="signature"
class ExtractField(StrEnum):
    CENTURY = "CENTURY"
    DAY = "DAY"
    DECADE = "DECADE"
    DOW = "DOW"
    DOY = "DOY"
    EPOCH = "EPOCH"
    HOUR = "HOUR"
    ISODOW = "ISODOW"
    ISOYEAR = "ISOYEAR"
    JULIAN = "JULIAN"
    MICROSECONDS = "MICROSECONDS"
    MILLENNIUM = "MILLENNIUM"
    MILLISECONDS = "MILLISECONDS"
    MINUTE = "MINUTE"
    MONTH = "MONTH"
    QUARTER = "QUARTER"
    SECOND = "SECOND"
    TIMEZONE = "TIMEZONE"
    TIMEZONE_HOUR = "TIMEZONE_HOUR"
    TIMEZONE_MINUTE = "TIMEZONE_MINUTE"
    WEEK = "WEEK"
    YEAR = "YEAR"
```
<!-- /dorm:sig -->

Closed set of PostgreSQL `extract(field FROM ...)` field names accepted by `pg.extract(...)`.

### `FrameBoundKind` {#FrameBoundKind}

<!-- dorm:sig pgdorm.typing:FrameBoundKind -->
```python title="signature"
class FrameBoundKind(StrEnum):
    UNBOUNDED_PRECEDING = "unbounded_preceding"
    CURRENT_ROW = "current_row"
    UNBOUNDED_FOLLOWING = "unbounded_following"
```
<!-- /dorm:sig -->

Unbounded/current-row window frame boundary markers (`UNBOUNDED_PRECEDING`, `CURRENT_ROW`, `UNBOUNDED_FOLLOWING`).

### `FrameOffsetDir` {#FrameOffsetDir}

<!-- dorm:sig pgdorm.typing:FrameOffsetDir -->
```python title="signature"
class FrameOffsetDir(StrEnum):
    PRECEDING = "preceding"
    FOLLOWING = "following"
```
<!-- /dorm:sig -->

Offset direction (`PRECEDING`, `FOLLOWING`) used in `(offset, direction)` window frame bounds.

### `GeneratedMode` {#GeneratedMode}

<!-- dorm:sig pgdorm.typing:GeneratedMode -->
```python title="signature"
class GeneratedMode(StrEnum):
    VIRTUAL = "virtual"
    STORED = "stored"
```
<!-- /dorm:sig -->

Generated column storage mode (`VIRTUAL` or `STORED`) accepted by `pg.generated(...)`.

### `GroupByKind` {#GroupByKind}

<!-- dorm:sig pgdorm.typing:GroupByKind -->
```python title="signature"
class GroupByKind(StrEnum):
    EXPR = "expr"
    ROLLUP = "rollup"
    CUBE = "cube"
    GROUPING_SETS = "grouping_sets"
```
<!-- /dorm:sig -->

`GROUP BY` clause variant (`EXPR`, `ROLLUP`, `CUBE`, `GROUPING_SETS`).

### `IndexOrder` {#IndexOrder}

<!-- dorm:sig pgdorm.typing:IndexOrder -->
```python title="signature"
class IndexOrder(StrEnum):
    ASC = ""
    DESC = "DESC"
    ASC_NULLS_FIRST = "ASC NULLS FIRST"
    DESC_NULLS_LAST = "DESC NULLS LAST"
```
<!-- /dorm:sig -->

Canonical B-tree index column sort direction and `NULLS` ordering.

### `OnCommit` {#OnCommit}

<!-- dorm:sig pgdorm.typing:OnCommit -->
```python title="signature"
class OnCommit(StrEnum):
    DELETE_ROWS = "delete_rows"
    DROP = "drop"
```
<!-- /dorm:sig -->

Temporary staging table `ON COMMIT` behavior (`DELETE_ROWS`, `DROP`).

### `OnDelete` {#OnDelete}

<!-- dorm:sig pgdorm.typing:OnDelete -->
```python title="signature"
class OnDelete(StrEnum):
    NO_ACTION = "no_action"
    RESTRICT = "restrict"
    CASCADE = "cascade"
    SET_NULL = "set_null"
    SET_DEFAULT = "set_default"
```
<!-- /dorm:sig -->

Foreign-key `ON DELETE` referential action (`NO_ACTION`, `RESTRICT`, `CASCADE`, `SET_NULL`, `SET_DEFAULT`).

### `PartitionStrategy` {#PartitionStrategy}

<!-- dorm:sig pgdorm.typing:PartitionStrategy -->
```python title="signature"
class PartitionStrategy(StrEnum):
    RANGE = "range"
    LIST = "list"
    HASH = "hash"
```
<!-- /dorm:sig -->

Declarative table partitioning strategy (`RANGE`, `LIST`, `HASH`).

### `SearchOrder` {#SearchOrder}

<!-- dorm:sig pgdorm.typing:SearchOrder -->
```python title="signature"
class SearchOrder(StrEnum):
    DEPTH = "depth"
    BREADTH = "breadth"
```
<!-- /dorm:sig -->

Recursive CTE `SEARCH DEPTH/BREADTH FIRST` traversal order.

### `SetOpKind` {#SetOpKind}

<!-- dorm:sig pgdorm.typing:SetOpKind -->
```python title="signature"
class SetOpKind(StrEnum):
    UNION = "union"
    UNION_ALL = "union_all"
    INTERSECT = "intersect"
    INTERSECT_ALL = "intersect_all"
    EXCEPT = "except"
    EXCEPT_ALL = "except_all"
```
<!-- /dorm:sig -->

SQL set-operation combinator kind (`UNION`, `UNION_ALL`, `INTERSECT`, `INTERSECT_ALL`, `EXCEPT`, `EXCEPT_ALL`).

### `SqlBranchKind` {#SqlBranchKind}

<!-- dorm:sig pgdorm.typing:SqlBranchKind -->
```python title="signature"
class SqlBranchKind(StrEnum):
    WHERE_CLAUSE = "where_clause"
    WHERE_PREDICATE = "where_predicate"
    HAVING_CLAUSE = "having_clause"
    HAVING_PREDICATE = "having_predicate"
    QUALIFY_CLAUSE = "qualify_clause"
    QUALIFY_PREDICATE = "qualify_predicate"
    AGG_FILTER_CLAUSE = "agg_filter_clause"
    AGG_FILTER_PREDICATE = "agg_filter_predicate"
    CASE_ARM = "case_arm"
    CASE_PREDICATE = "case_predicate"
    COALESCE_ARG = "coalesce_arg"
    NULLIF_OUTCOME = "nullif_outcome"
    JOIN_MATCH = "join_match"
    JOIN_PREDICATE = "join_predicate"
    SET_OP_BRANCH = "set_op_branch"
    RECURSIVE_CTE = "recursive_cte"
    DML_MATCH = "dml_match"
    ON_CONFLICT_OUTCOME = "on_conflict_outcome"
    MERGE_ARM = "merge_arm"
```
<!-- /dorm:sig -->

Structural SQL AST branch taxonomy (19 variants across `WHERE`, `HAVING`, `QUALIFY`, `FILTER`, `CASE`, `COALESCE`, `NULLIF`, outer joins, set ops, recursive CTEs, DML, `ON CONFLICT`, and `MERGE`). See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

## Programmable Object Types

### `AssignStmt` {#AssignStmt}

<!-- dorm:sig pgdorm.typing:AssignStmt -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class AssignStmt:
    target: ExprBase
    expr: ExprBase
```
<!-- /dorm:sig -->

PL/pgSQL assignment statement node (`target := expr;`).

### `Body` {#Body}

<!-- dorm:sig pgdorm.typing:Body -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Body:
    stmts: tuple[Stmt, ...]
```
<!-- /dorm:sig -->

PL/pgSQL trigger function body container.

### `FunctionVariant` {#FunctionVariant}

<!-- dorm:sig pgdorm.typing:FunctionVariant -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class FunctionVariant:
    schema: str
    name: str
    args: tuple[tuple[str, str], ...]
    returns_pg_type: str
    volatility: Volatility
    parallel: Parallel
    strict: bool
    body_kind: Literal["return", "atomic"]
    body_sql: str
    returns_nullable: bool = False
    comment: str | None = None
    extensions: tuple[str, ...] = ()
```
<!-- /dorm:sig -->

Compiled metadata for a single `@pg.function` overload signature.

### `IfStmt` {#IfStmt}

<!-- dorm:sig pgdorm.typing:IfStmt -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class IfStmt:
    cond: Expr[bool]
    then_stmts: tuple[Stmt, ...]
    else_stmts: tuple[Stmt, ...] = ()
```
<!-- /dorm:sig -->

PL/pgSQL conditional branch statement node.

### `RaiseExceptionStmt` {#RaiseExceptionStmt}

<!-- dorm:sig pgdorm.typing:RaiseExceptionStmt -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RaiseExceptionStmt:
    message: str
    args: tuple[Expr[object], ...] = ()
    errcode: str | None = None
```
<!-- /dorm:sig -->

PL/pgSQL `RAISE EXCEPTION` statement node.

### `RecordRef` {#RecordRef}

<!-- dorm:sig pgdorm.typing:RecordRef -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RecordRef[M]:
    qualifier: str
    accessed_cols: set[str] | None = None
```
<!-- /dorm:sig -->

Typed proxy for `NEW` or `OLD` trigger record columns.

### `ReturnStmt` {#ReturnStmt}

<!-- dorm:sig pgdorm.typing:ReturnStmt -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ReturnStmt:
    expr: RecordRef[Any] | ExprBase | None = None  # typing-boundary: generic record ref
```
<!-- /dorm:sig -->

PL/pgSQL `RETURN` statement node.

### `SqlFunction` {#SqlFunction}

<!-- dorm:sig pgdorm.typing:SqlFunction -->
```python title="signature"
class SqlFunction[R]:
    schema: str
    name: str
    @property
    def qualified_name(self) -> str: ...
    @property
    def variants(self) -> tuple[FunctionVariant, ...]: ...
    @property
    def volatility(self) -> Volatility: ...
    @property
    def extensions(self) -> tuple[str, ...]: ...
    def overload(
        self,
        *,
        volatility: Volatility | None = None,
        parallel: Parallel | None = None,
        strict: bool | None = None,
        comment: str | None = None,
        volatility_override: str | None = None,
    ) -> Callable[[Callable[..., object]], SqlFunction[R]]: ...
    def to_ddl(self, *, or_replace: bool = True) -> tuple[RustCompiledDdl, ...]: ...
    def to_drop_ddl(
        self, *, if_exists: bool = True, cascade: bool = False
    ) -> tuple[RustCompiledDdl, ...]: ...
```
<!-- /dorm:sig -->

Typed SQL-standard function descriptor supporting `.overload(...)` and DDL compilation.

### `SqlReportTargets` {#SqlReportTargets}

<!-- dorm:sig pgdorm.typing:SqlReportTargets -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SqlReportTargets:
    show_term: bool = False
    show_missing: bool = False
    json_paths: tuple[Path, ...] = ()
    lcov_paths: tuple[Path, ...] = ()
    cobertura_paths: tuple[Path, ...] = ()
    codequality_paths: tuple[Path, ...] = ()
    probes_paths: tuple[Path, ...] = ()
```
<!-- /dorm:sig -->

Parsed SQL coverage output destinations (`term`, `term-missing`, `json:`, `lcov:`, `cobertura:`, `codequality:`, `probes:`) shared by the pytest plugin and `pgdorm sql-cov` (`pgdorm-wirecov`).

### `Stmt` {#Stmt}

<!-- dorm:sig pgdorm.typing:Stmt -->
```python title="signature"
type Stmt = IfStmt | RaiseExceptionStmt | AssignStmt | ReturnStmt
```
<!-- /dorm:sig -->

Union of all PL/pgSQL statement AST nodes.

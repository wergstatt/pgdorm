# Typing & Testing Reference

Public typing primitives in `pgdorm.typing` (strictly types, protocols, and aliases — zero runtime helper functions) and zero-mock PostgreSQL test helpers in `pgdorm.testing`.

For usage guides, see [Testing Your App](../story/20_testing_your_app.md) and [Library Authors](../guide/library-authors.md).

---

## `pgdorm.typing` — Typing-Only Protocols & Aliases

These symbols are exported exclusively from `pgdorm.typing` for static type checking and generic library code.

### `AliasedExpr` {#AliasedExpr}

<!-- dorm:sig pgdorm.typing:AliasedExpr -->
```python title="signature"
class AliasedExpr[T](NamedExpr[T]):
    @property
    def alias_name(self) -> str: ...
    @property
    def inner(self) -> Expr[T]: ...
```
<!-- /dorm:sig -->

Typed expression bound to an explicit SQL `AS <alias>` output column name via `.alias(...)`; usable as a typed subscript key on `Cte[expr]` / `LateralSubquery[expr]` and in `.order_by(expr.asc())`.

### `BoundCol` {#BoundCol}

<!-- dorm:sig pgdorm.typing:BoundCol -->
```python title="signature"
class BoundCol[OwnerT, T](Col[T]):
    @overload
    def to[V](
        self: BoundCol[OwnerT, V | None], value: V | Expr[V] | Expr[V | None] | UnsetType | None
    ) -> Assign[OwnerT]: ...
    @overload
    def to(self, value: T | Expr[T] | UnsetType) -> Assign[OwnerT]: ...
```
<!-- /dorm:sig -->

Column descriptor parameterized by both its owning `Table` subclass (`OwnerT`) and value type (`T`), enabling overloaded table-typed lookups such as `pool.get(Guest.public_id, badge)` and `pool.update(key, patch, by=Guest.email)`.

### `ColBase` {#ColBase}

<!-- dorm:sig pgdorm.typing:ColBase -->
```python title="signature"
class ColBase[T = _AnyCol](Expr[T]):
    @property
    def qualifier(self) -> str: ...
    @property
    def pg_type_info(self) -> PgType: ...
    def for_alias(self, alias_name: str) -> ColBase[T]: ...
    def alias(self, name: str) -> AliasedExpr[T]: ...
    @overload
    def to[V](
        self: ColBase[V | None], value: V | Expr[V] | Expr[V | None] | UnsetType | None
    ) -> Assign[_AnyCol]: ...
    @overload
    def to(self, value: T | Expr[T] | UnsetType) -> Assign[_AnyCol]: ...
```
<!-- /dorm:sig -->

Non-generic runtime base class of `Col[T]`, used in generic helper signatures that accept any column descriptor regardless of its Python value type.

### `DdlLockMode` {#DdlLockMode}

<!-- dorm:sig pgdorm.typing:DdlLockMode -->
```python title="signature"
class LockMode(IntEnum):
    NONE = 1
    ACCESS_SHARE = 2
    ROW_SHARE = 3
    ROW_EXCLUSIVE = 4
    SHARE_UPDATE_EXCLUSIVE = 5
    SHARE = 6
    SHARE_ROW_EXCLUSIVE = 7
    EXCLUSIVE = 8
    ACCESS_EXCLUSIVE = 9
```
<!-- /dorm:sig -->

Lock severity level (`NONE`, `SHARE_UPDATE_EXCLUSIVE`, `SHARE`, `SHARE_ROW_EXCLUSIVE`, `ACCESS_EXCLUSIVE`) attached to compiled `MigrationStep` entries.

### `LocalSettings` {#LocalSettings}

<!-- dorm:sig pgdorm.typing:LocalSettings -->
```python title="signature"
class LocalSettings(Protocol):
    def items(self) -> Iterable[tuple[str | _SettingKey, SettingValue]]: ...
```
<!-- /dorm:sig -->

Structural mapping protocol accepted by `TxOptions(local_settings=...)`, `ExplainOptions(local_settings=...)`, `Pool.as_role(..., local_settings=...)`, and `assert_rls_coverage(..., local_settings=...)`, binding typed `pgd.setting(...)` descriptors or GUC names to transaction-scoped `set_config(..., true)` values.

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
type DmlStatement = (
    Insert[object]
    | InsertMany[object]
    | Update[object]
    | UpdateMany[object]
    | Delete[object]
    | Truncate[object]
    | Merge[object, object]
    | Returning[object]
    | WriteWithQuery[object]
)
```
<!-- /dorm:sig -->

### `Generated` {#Generated}

<!-- dorm:sig pgdorm.typing:Generated -->
```python title="signature"
class Generated:
    col: ColBase
    expr: ExprNode
    expr_sql: str
```
<!-- /dorm:sig -->

Typed binding returned from `@classmethod def __generated__(cls) -> tuple[Generated, ...]`.

### `TableConstraint` {#TableConstraint}

<!-- dorm:sig pgdorm.typing:TableConstraint -->
```python title="signature"
class TableConstraint: ...
```
<!-- /dorm:sig -->

Union of all table-level constraint and partitioning descriptors returned from `@classmethod def __constraints__(cls) -> tuple[TableConstraint, ...]`.

### `UnnestSource` {#UnnestSource}

<!-- dorm:sig pgdorm.typing:UnnestSource -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class UnnestSource:
    columns: frozendict[str, tuple[object, ...]]
    col_types: frozendict[str, str]
    alias_name: str = "u"
    with_ordinality: bool = True
    column_types: tuple[PgType, ...] = ()
    column_arrays: tuple[tuple[object, ...], ...] = ()
```
<!-- /dorm:sig -->

Typed inline `unnest($1::T[], ...) WITH ORDINALITY` table source returned by `pgd.unnest(...)`, exposing `.as_(alias)`, `.col(name, py_type)`, `.ord`, and column attribute access.

Union of all write DML statement builders.

### `ExprArg` {#ExprArg}

<!-- dorm:sig pgdorm.typing:ExprArg -->
```python title="signature"
type ExprArg[T] = T | Expr[T]
```
<!-- /dorm:sig -->

Accepted operand type for `pgd.func(...)`, `pgd.case(...)`, and expression operators.

### `ExprBase` {#ExprBase}

<!-- dorm:sig pgdorm.typing:ExprBase -->
```python title="signature"
class ExprBase:
    @property
    def node(self) -> _a.ExprNode: ...
    def to_ddl_sql(self) -> str: ...
    def to_policy_sql(self) -> str: ...
    def policy_subqueries(self) -> tuple[_a.PolicySubqueryCheck, ...]: ...
    def contains_aggregate(self) -> bool: ...
    def contains_window(self) -> bool: ...
    def alias(self, name: str) -> ExprBase: ...
    def asc(self, *, nulls_first: bool | None = None, nulls_last: bool | None = None) -> OrderSpec: ...
    def desc(self, *, nulls_first: bool | None = None, nulls_last: bool | None = None) -> OrderSpec: ...
```
<!-- /dorm:sig -->

Non-generic base class of `Expr[T]` and `ValueExpr[T]`.

### `HydrationTarget` {#HydrationTarget}

<!-- dorm:sig pgdorm.typing:HydrationTarget -->
```python title="signature"
type HydrationTarget = object
```
<!-- /dorm:sig -->

Target class accepted by `.into(...)` hydration helpers (slot-backed `Table`, Pydantic `BaseModel`, or dataclass).

### `Interval` {#Interval}

<!-- dorm:sig pgdorm.typing:Interval -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Interval:
    months: int = 0
    days: int = 0
    microseconds: int = 0
```
<!-- /dorm:sig -->

Re-export of `pgdorm.Interval` for exact PostgreSQL `interval` (`months`, `days`, `microseconds`) annotations.

### `JsonScalar` {#JsonScalar}

<!-- dorm:sig pgdorm.typing:JsonScalar -->
```python title="signature"
type JsonScalar = bool | int | float | str | None
```
<!-- /dorm:sig -->

JSON scalar leaf type used in `JsonValue` and `JsonObject`.

### `NamedExpr` {#NamedExpr}

<!-- dorm:sig pgdorm.typing:NamedExpr -->
```python title="signature"
class NamedExpr[T](Expr[T]):
    @property
    def name(self) -> str: ...
```
<!-- /dorm:sig -->

Expression carrying a statically known SQL output column name (produced by `.alias(...)`, `cte[key]`, `lateral[key]`, `unnest.col(...)`, or recursive CTE metadata properties `.search_col` / `.cycle_flag` / `.cycle_path`).

### `ParamRefBase` {#ParamRefBase}

<!-- dorm:sig pgdorm.typing:ParamRefBase -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ParamRefBase:
    name: str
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
    | Decimal
    | UUID
    | date
    | datetime
    | time
    | timedelta
    | Interval
    | Point
    | Box
    | IPv4Address
    | IPv6Address
    | IPv4Interface
    | IPv6Interface
    | IPv4Network
    | IPv6Network
    | Enum
    | None
)
```
<!-- /dorm:sig -->

Union of scalar Python types natively encoded/decoded by the binary wire codec.

### `PolicyCmd` {#PolicyCmd}

<!-- dorm:sig pgdorm.typing:PolicyCmd -->
```python title="signature"
class PolicyCmd(StrEnum):
    ALL = "ALL"
    SELECT = "SELECT"
    INSERT = "INSERT"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
```

Used in: [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md)
<!-- /dorm:sig -->

Strict `StrEnum` command scope (`ALL`, `SELECT`, `INSERT`, `UPDATE`, `DELETE`) for `pgdm.CreatePolicy(..., cmd=...)`.

### `QueryRow` {#QueryRow}

<!-- dorm:sig pgdorm.typing:QueryRow -->
```python title="signature"
type QueryRow = object
```
<!-- /dorm:sig -->

Row shape returned by `Select[T]` and `RETURNING` projections.

### `ReadPipeline` {#ReadPipeline}

<!-- dorm:sig pgdorm.typing:ReadPipeline -->
```python title="signature"
class ReadPipeline:
    def add[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> PipeHandle[T]: ...
    @overload
    def get[T: Table](self, target: type[T], pk_value: PgKeyValue) -> PipeHandle[T]: ...
    @overload
    def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> PipeHandle[T]: ...
    @overload
    def exists(self, target: Select[object]) -> PipeHandle[bool]: ...
    @overload
    def exists(self, target: type[Table], pk_value: PgKeyValue) -> PipeHandle[bool]: ...
    @overload
    def exists[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> PipeHandle[bool]: ...
    @overload
    def exists[V](self, target: Col[V], pk_value: V) -> PipeHandle[bool]: ...
    @overload
    def scalar[V](self, stmt: Expr[V]) -> PipeHandle[V]: ...
    @overload
    def scalar[T](self, stmt: ReadQuery[tuple[T]]) -> PipeHandle[T]: ...
    @overload
    def scalar(self, stmt: object) -> PipeHandle[object]: ...
    def wave(self, fn: Callable[[Self], None]) -> Callable[[Self], None]: ...
    async def flush(self) -> None: ...
```

Used in: [Ch. 10 — Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)
<!-- /dorm:sig -->

Read-only 1-RTT wire pipeline returned by `ReadPool.pipeline()` and `ReadTransaction.pipeline()`. Statically restricts queued operations to read queries (`add`, `get`, `exists`, `scalar`, `scalar_or_none`).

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

### `Setting` {#Setting}

<!-- dorm:sig pgdorm.typing:Setting -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Setting[T](SettingBase):
    name: str
    value_type: type[T]
    pg_type: str = ""
```
<!-- /dorm:sig -->

Typed PostgreSQL GUC setting descriptor returned by `pgd.setting(name, value_type)`. Provides `.current(...)` for typed `current_setting(...)` expressions and `.encode(val)` for `local_settings={SETTING: val}` bindings.

### `Statement` {#Statement}

<!-- dorm:sig pgdorm.typing:Statement -->
```python title="signature"
type Statement = ReadQuery[object] | DmlStatement
```
<!-- /dorm:sig -->

Union of all compilable SQL statement builders.

### `TableMeta` {#TableMeta}

<!-- dorm:sig pgdorm.typing:TableMeta -->
```python title="signature"
class TableMeta(type): ...
```
<!-- /dorm:sig -->

Metaclass for `pgd.Table` and `pgd.TypeTable` that validates schema lint rules, generates `__slots__`, and builds `Col` descriptors.

### `TableRef` {#TableRef}

<!-- dorm:sig pgdorm.typing:TableRef -->
```python title="signature"
type TableRef = AnyTableLike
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

Internal parameter reference created for `pgd.prepare(lambda x: ...)` lambda placeholders whose PostgreSQL type is inferred from the surrounding column comparison.

### `GrantKind` {#GrantKind}

<!-- dorm:sig pgdorm.typing:GrantKind -->
```python title="signature"
type GrantKind = Literal["schema", "table", "tables", "sequences"]
```
<!-- /dorm:sig -->

Literal target kind (`"schema" | "table" | "tables" | "sequences"`) of a declarative `pgd.Grant`.

### `PolicySubqueryCheck` {#PolicySubqueryCheck}

<!-- dorm:sig pgdorm.typing:PolicySubqueryCheck -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PolicySubqueryCheck:
    schema: str | None
    table: str
    is_correlated: bool
    filtered_cols: tuple[str, ...] = ()
    allow_seq_scan_reason: str | None = None
```
<!-- /dorm:sig -->

Metadata extracted from correlated or uncorrelated subqueries inside a `pgd.Policy` for closed-world table and leftmost-index validation.

### `ResolvedPolicy` {#ResolvedPolicy}

<!-- dorm:sig pgdorm.typing:ResolvedPolicy -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedPolicy:
    name: str
    cmd: PolicyCmd
    permissive: bool = True
    roles: tuple[str, ...] = ()
    using_sql: str | None = None
    with_check_sql: str | None = None
    using_expr: ExprNode | None = None
    with_check_expr: ExprNode | None = None
    subquery_checks: tuple[PolicySubqueryCheck, ...] = ()
```
<!-- /dorm:sig -->

Compiled table-level RLS policy descriptor attached to `Table.__pg_resolved_policies__`.

### `ValueExpr` {#ValueExpr}

<!-- dorm:sig pgdorm.typing:ValueExpr -->
```python title="signature"
type ValueExpr[T] = Expr[T]
```
<!-- /dorm:sig -->

Typed value expression protocol/base shared by `Col[T]` and `Expr[T]`.

### `BoolPredicate` {#BoolPredicate}

<!-- dorm:sig pgdorm.typing:BoolPredicate -->
```python title="signature"
type BoolPredicate = Expr[bool] | Expr[bool | None]
```
<!-- /dorm:sig -->

Typed boolean predicate accepted across `where()`, `having()`, `Check`, `Index(where=...)`, `Exclude(where=...)`, `Policy`, `on=`, and aggregate `filter=` positions — matches both `Expr[bool]` and bare `Col[bool]`.

### `InfixOpBase` {#InfixOpBase}

<!-- dorm:sig pgdorm.typing:InfixOpBase -->
```python title="signature"
class InfixOpBase:
    symbol: str
    extension: Extension | None
```
<!-- /dorm:sig -->

Non-generic runtime base class of `pgd.InfixOp[R]` used in helper signatures accepting any typed extension infix operator.

### `ResolvedExclude` {#ResolvedExclude}

<!-- dorm:sig pgdorm.typing:ResolvedExclude -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedExclude:
    name: str
    using: IndexMethod | str = IndexMethod.GIST
    elements: tuple[tuple[str, str], ...] = ()
    where_sql: str | None = None
    where_expr: ExprNode | None = None
```
<!-- /dorm:sig -->

Compiled table-level `EXCLUDE` constraint descriptor attached to `Table.__pg_resolved_excludes__` and passed to the DDL compiler.

### `AsofDirection` {#AsofDirection}

<!-- dorm:sig pgdorm.typing:AsofDirection -->
```python title="signature"
class AsofDirection(StrEnum):
    BACKWARD = "backward"
    FORWARD = "forward"
    BACKWARD_STRICT = "backward_strict"
    FORWARD_STRICT = "forward_strict"
```
<!-- /dorm:sig -->

Direction enum for temporal as-of joins (`LEFT` / `BACKWARD` / `FORWARD` bounds).

### `IndexMethod` {#IndexMethod}

<!-- dorm:sig pgdorm.typing:IndexMethod -->
```python title="signature"
class IndexMethod(StrEnum):
    BTREE = "btree"
    GIN = "gin"
    GIST = "gist"
    BRIN = "brin"
    HASH = "hash"
```
<!-- /dorm:sig -->

PostgreSQL index access method enum (`BTREE`, `HASH`, `GIST`, `SPGIST`, `GIN`, `BRIN`).

### `UniqueNulls` {#UniqueNulls}

<!-- dorm:sig pgdorm.typing:UniqueNulls -->
```python title="signature"
class UniqueNulls(StrEnum):
    DISTINCT = "distinct"
    NOT_DISTINCT = "not_distinct"
```
<!-- /dorm:sig -->

Null handling mode enum for `UNIQUE` constraints and indexes (`DISTINCT` / `NOT DISTINCT`).

### `Volatility` {#Volatility}

<!-- dorm:sig pgdorm.typing:Volatility -->
```python title="signature"
class Volatility(StrEnum):
    IMMUTABLE = "immutable"
    STABLE = "stable"
    VOLATILE = "volatile"
```
<!-- /dorm:sig -->

PostgreSQL function volatility enum (`IMMUTABLE`, `STABLE`, `VOLATILE`).

### Re-exported Symbols in `pgdorm.typing`

All remaining symbols in `pgdorm.typing.__all__` are direct re-exports of public types from `pgdorm` (documented in [Models & Types](models-and-types.md), [Queries & DML](queries-and-dml.md), [Expressions & Functions](expressions-and-functions.md), and [Runtime & Pool](runtime-and-pool.md)) and `pgdorm.migrate` (documented in [Migrations: Runner](migrations-runner.md), [Snapshots & Diff](migrations-snapshots-and-diff.md), and [Operations](migrations-ops.md)).

---

## `pgdorm.testing` — Zero-Mock Test Helpers

`pgdorm` enforces a zero-mock testing pyramid against live PostgreSQL. Import these helpers from `pgdorm.testing` (`testcontainers` is imported lazily on first container creation).

### `PG18_IMAGE` {#PG18_IMAGE}

<!-- dorm:sig pgdorm.testing:PG18_IMAGE -->
```python title="signature"
PG18_IMAGE = "postgres:18-alpine"
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Default Docker image tag (`postgres:18-alpine`) used by `postgres_container(...)`.

### `PG19_IMAGE` {#PG19_IMAGE}

<!-- dorm:sig pgdorm.testing:PG19_IMAGE -->
```python title="signature"
PG19_IMAGE = "postgres:19-alpine"
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Next-major Docker image tag (`postgres:19-alpine`) accepted by `postgres_container(image=PG19_IMAGE)` and `make_db_fixtures(..., image=PG19_IMAGE)`.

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
    admin_dsn: str | None = None
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Immutable connection metadata for a running PostgreSQL test container or external `--dsn` override.

### `SnapshotValue` {#SnapshotValue}

<!-- dorm:sig pgdorm.testing:SnapshotValue -->
```python title="signature"
type SnapshotValue = _SnapshotAtom | Sequence[SnapshotValue]
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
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

### `SqlCoverageConfig` {#SqlCoverageConfig}

<!-- dorm:sig pgdorm.testing:SqlCoverageConfig -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCoverageConfig:
    sources: Sequence[str] = ()
    include_internal: bool = False
    capture_probe_sql: bool = False
    root: Path | str | None = None
    strict: bool = False
    include_unexecuted_prepared: bool = False
    exact_counts: bool = False
    omit: Sequence[str] = ()
```

Used in: [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md)
<!-- /dorm:sig -->

Immutable configuration (`sources`, `include_internal`, `capture_probe_sql`, `root`, `strict`, `include_unexecuted_prepared`, `exact_counts`, `omit`) passed to `sql_coverage(...)` and `SqlCoverageRecorder(...)`. See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

### `SqlCoverageRecorder` {#SqlCoverageRecorder}

<!-- dorm:sig pgdorm.testing:SqlCoverageRecorder -->
```python title="signature"
class SqlCoverageRecorder:
    @classmethod
    def pause(cls) -> Generator[None]: ...
    def install_session(self) -> None: ...
    def uninstall_session(self) -> None: ...
    def reset(self) -> None: ...
    def record_rollup_direct(
        self,
        *,
        rollup_key: str,
        branches: tuple[SqlBranch, ...],
        callsites: tuple[SqlCallsite, ...],
        hits: Sequence[bool] | None,
    ) -> None: ...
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
    pool_mode: PoolMode = PoolMode.DIRECT,
    max_size: int = 4,
    keep_on_failure: bool = False,
) -> dict[str, object]: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

3-line `conftest.py` helper returning xdist-safe `pg_dsn`, `pg_template`, and per-test `db` pytest fixtures for a `pgd.Registry` or table sequence.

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
    param_names: tuple[str, ...] | None = None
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

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Session-scoped async context manager that creates a dedicated template database, runs `tables` (`create_all`) and `setup(pool)` once, and exposes `async with tpl.clone() as db:` to provision fast per-test isolated `TestDB` clones over native wire DDL (`CREATE DATABASE ... TEMPLATE ...`) with automatic per-test schema fallback on `InsufficientPrivilegeError` (`42501`) and teardown connection-leak checks (`check_leaks`, `strict_leaks`, `keep_on_failure`).

### `TestDB` {#TestDB}

<!-- dorm:sig pgdorm.testing:TestDB -->
```python title="signature"
class TestDB(Pool):
    async def close(self) -> None: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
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

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Compile `stmt` without a database connection and assert exact canonical SQL plus optional `param_types`, `cacheable`, and `requires_pg19` metadata.

### `assert_rls_coverage` {#assert_rls_coverage}

<!-- dorm:sig pgdorm.testing:assert_rls_coverage -->
```python title="signature"
async def assert_rls_coverage(
    admin_pool: ReadPool,
    table: type[Table],
    *,
    role: Role,
    local_settings: LocalSettings | None = None,
    policies: Sequence[str] | None = None,
    fail_on_missing: bool = True,
) -> SqlCoverageReport: ...
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Verify that every matching Row-Level Security `Policy` `USING` predicate on `table` has both `allowed` and `filtered_out` rows under `role` and `local_settings`, executing a single read-only 1-RTT pipeline on `admin_pool` (with `SqlCoverageRecorder.pause()` active so admin probes never pollute application SQL coverage). Raises `AssertionError` when `fail_on_missing=True` and any policy misses either branch, returning a `SqlCoverageReport` suitable for merging into session coverage. See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

### `assert_sql_cov` {#assert_sql_cov}

<!-- dorm:sig pgdorm.testing:assert_sql_cov -->
```python title="signature"
def assert_sql_cov(
    report: SqlCoverageReport,
    *,
    fail_under: float = 100.0,
    allow_unprobeable: bool = False,
    allow_probe_errors: bool = False,
) -> None: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Assert that a `SqlCoverageReport` meets `fail_under` branch coverage with no probe errors (`allow_probe_errors=False` by default) and no unacknowledged unprobeable queries (`allow_unprobeable=False`), formatting missed branch, probe-error, and unprobeable diagnostics on failure.

### `assert_wire` {#assert_wire}

<!-- dorm:sig pgdorm.testing:assert_wire -->
```python title="signature"
async def assert_wire(
    target: _Traceable,
    *,
    rtts: int | Matcher | None = None,
    queries: int | Matcher | None = None,
    max_queries: int | None = None,
    shapes: int | Matcher | None = None,
    sql: Sequence[_SqlExpectation] | Matcher | None = None,
    prepared_hits: bool | None = None,
    no_n_plus_1: bool | int = False,
) -> AsyncGenerator[Trace]: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Async context manager wrapping `target.trace()` (`Pool`, `ReadPool`, `ScopedPool`, `ScopedReadPool`, `DualPool`, or `TestDB`) that yields the live `Trace` and asserts wire round-trip counts (`rtts`), statement counts (`queries`, `max_queries`), distinct non-zero SQL `shape_hash` counts (`shapes`), executed SQL sequences (`sql`, composable with `Matcher` and `re.Pattern`), prepared-statement cache hits (`prepared_hits`), and N+1 query absence (`no_n_plus_1`), appending `tr.format_report()` on failure while letting exceptions raised inside the block propagate untouched.

### `assert_matches` {#assert_matches}

<!-- dorm:sig pgdorm.testing:assert_matches -->
```python title="signature"
@overload
def assert_matches[T](actual: T, expected: object, /) -> T: ...

@overload
def assert_matches[T](actual: T, /, **fields: object) -> T: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Assert that a slotted `pgd.Table` row, DTO, dataclass, Pydantic model, mapping, or sequence partially matches an expected subtree — accepting nested dicts, sequences, compiled `re.Pattern` regexes, predicates, composable `Matcher` objects, or keyword fields (`assert_matches(row, code="EU")`) — while ignoring unspecified fields and returning `actual` for fluent chaining.

### `Factory` {#Factory}

<!-- dorm:sig pgdorm.testing:Factory -->
```python title="signature"
class Factory[T: Table](_FactoryBase):
    @property
    def table(self) -> type[T]: ...
    @property
    def fk_aliases(self) -> tuple[str, ...]: ...
    def reset(self) -> None: ...
    def build(
        self,
        *,
        use: Table | Sequence[Table] = (),
        **overrides: _FactoryOverride,
    ) -> T: ...
    def build_many(
        self,
        count_or_rows: _BatchSpec,
        *,
        use: Table | Sequence[Table] = (),
        **overrides: _FactoryOverride,
    ) -> list[T]: ...
    async def create_many(
        self,
        pool: _InsertExecutor,
        count_or_rows: _BatchSpec,
        *,
        use: Table | Sequence[Table] = (),
        **overrides: _FactoryOverride,
    ) -> list[T]: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Graph-aware test data factory returned by `make_factory(Table)`. Call `await factory(pool, use=..., **overrides)` to topologically insert missing required foreign-key parents and persist `T` (taking a 1-RTT fast path without an outer transaction when no parents need creating, while pausing SQL coverage recording), `await factory.create_many(pool, count_or_rows, use=..., **overrides)` for batched multi-row inserts with shared non-unique parents, `factory.build(...)` / `factory.build_many(...)` for synchronous unsaved rows, `factory.fk_aliases` to inspect relationship kwargs, and `factory.reset()` to reset sequence counters.

### `make_factory` {#make_factory}

<!-- dorm:sig pgdorm.testing:make_factory -->
```python title="signature"
def make_factory[T: Table](
    table: type[T],
    *,
    defaults: _FactoryDefaults | None = None,
    factories: Mapping[type[Table], _FactoryBase] | None = None,
) -> Factory[T]: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Build a typed, graph-aware `Factory[T]` for a concrete `pgd.Table` subclass, with optional static or sequence-parameterized `defaults=` and custom parent `factories={ParentTable: parent_factory}` overrides.

### `build` {#build}

<!-- dorm:sig pgdorm.testing:build -->
```python title="signature"
def build[T: Table](
    table: type[T], *, use: Table | Sequence[Table] = (), **overrides: _FactoryOverride
) -> T: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

One-shot synchronous helper that constructs an unsaved `pgd.Table` instance with schema-derived defaults and unique sequence values without touching PostgreSQL, accepting `use=` parent rows and column or FK-alias overrides.

### `create` {#create}

<!-- dorm:sig pgdorm.testing:create -->
```python title="signature"
async def create[T: Table](
    pool: _InsertExecutor,
    table: type[T],
    *,
    use: Table | Sequence[Table] = (),
    **overrides: _FactoryOverride,
) -> T: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

One-shot async helper that topologically creates any missing required foreign-key parents and inserts a `pgd.Table` row through `pool` or a transaction, sharing per-table sequence counters so repeated inline calls never collide on unique columns.

### `Matcher` {#Matcher}

<!-- dorm:sig pgdorm.testing:Matcher -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Matcher:
    label: str
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Immutable composable value matcher for `assert_matches()`. Combine matchers with `&` (logical AND), `|` (logical OR), and `~` (logical NOT) to express compound assertions with path-indexed failure diffs.

### `anything` {#anything}

<!-- dorm:sig pgdorm.testing:anything -->
```python title="signature"
def anything() -> Matcher: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` that accepts any value (including `None`), asserting only that a key or attribute is present.

### `not_none` {#not_none}

<!-- dorm:sig pgdorm.testing:not_none -->
```python title="signature"
def not_none() -> Matcher: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` that accepts any value other than `None`, useful for asserting server-generated primary keys or timestamps are populated.

### `any_of` {#any_of}

<!-- dorm:sig pgdorm.testing:any_of -->
```python title="signature"
def any_of(*options: object) -> Matcher: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` satisfied when the actual value matches at least one of the given exact values, subtrees, regexes, predicates, or nested `Matcher` options (equivalent to chaining with `|`).

### `contains` {#contains}

<!-- dorm:sig pgdorm.testing:contains -->
```python title="signature"
def contains(item: object, /) -> Matcher: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` that checks membership (`item in actual`) across strings, bytes, sequences, sets, and mappings, or matches a sequence/set containing at least one element satisfying a nested `Matcher`.

### `is_` {#is_}

<!-- dorm:sig pgdorm.testing:is_ -->
```python title="signature"
def is_(target: object, /) -> Matcher: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` enforcing strict object identity (`actual is target`), distinguishing `TypeTable` enum singletons from raw integer values inside nested records or mappings.

### `ne` {#ne}

<!-- dorm:sig pgdorm.testing:ne -->
```python title="signature"
def ne(value: object, /) -> Matcher: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` that matches any value not equal to `value` under bool-strict equality (`True` and `1` are treated as distinct, matching `assert_matches` semantics).

### `instance_of` {#instance_of}

<!-- dorm:sig pgdorm.testing:instance_of -->
```python title="signature"
@overload
def instance_of(expected_type: _TypeSpec, expected: object, /) -> Matcher: ...

@overload
def instance_of(expected_type: _TypeSpec, /, **fields: object) -> Matcher: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` asserting `isinstance(actual, expected_type)` (accepting a single class, union type, or non-empty tuple of types) and optionally checking a nested `expected` pattern or keyword `**fields` on the matched instance.

### `unordered` {#unordered}

<!-- dorm:sig pgdorm.testing:unordered -->
```python title="signature"
def unordered(items: Sequence[object], /) -> Matcher: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` checking that a sequence or set matches `items` in any order via an exact 1-to-1 bijection, supporting nested dicts and `Matcher` elements.

### `each` {#each}

<!-- dorm:sig pgdorm.testing:each -->
```python title="signature"
@overload
def each(expected: object, /) -> Matcher: ...

@overload
def each(**fields: object) -> Matcher: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` asserting that every element of a sequence or set satisfies a positional `expected` pattern or keyword `**fields`.

### `has_length` {#has_length}

<!-- dorm:sig pgdorm.testing:has_length -->
```python title="signature"
def has_length(expected: int | Matcher, /) -> Matcher: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` asserting that `len(actual)` equals a non-negative integer or satisfies a nested `Matcher` (such as `has_length(ge(2))`).

### `matching` {#matching}

<!-- dorm:sig pgdorm.testing:matching -->
```python title="signature"
def matching(predicate: Callable[..., object], /, *, label: str | None = None) -> Matcher: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Wrap a callable predicate into a composable `Matcher` (supporting `&`, `|`, and `~`) with an optional human-readable `label=` for failure diagnostics.

### `gt` {#gt}

<!-- dorm:sig pgdorm.testing:gt -->
```python title="signature"
def gt(bound: object, /) -> Matcher: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` asserting `actual > bound` under bool-strict comparison.

### `ge` {#ge}

<!-- dorm:sig pgdorm.testing:ge -->
```python title="signature"
def ge(bound: object, /) -> Matcher: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` asserting `actual >= bound` under bool-strict comparison.

### `lt` {#lt}

<!-- dorm:sig pgdorm.testing:lt -->
```python title="signature"
def lt(bound: object, /) -> Matcher: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` asserting `actual < bound` under bool-strict comparison.

### `le` {#le}

<!-- dorm:sig pgdorm.testing:le -->
```python title="signature"
def le(bound: object, /) -> Matcher: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Return a `Matcher` asserting `actual <= bound` under bool-strict comparison.

### `vet_plans` {#vet_plans}

<!-- dorm:sig pgdorm.testing:vet_plans -->
```python title="signature"
@overload
async def vet_plans(
    pool: Pool,
    statements: Iterable[Executable[object]],
    *,
    policy: ExplainPolicy | None = None,
    options: ExplainOptions | None = None,
) -> VetReport: ...

@overload
async def vet_plans(
    pool: ReadPool,
    statements: Iterable[ReadQuery[object]],
    *,
    policy: ExplainPolicy | None = None,
    options: ExplainOptions | None = None,
) -> VetReport: ...
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Runs PostgreSQL `EXPLAIN` (defaulting to `GENERIC_PLAN` + `BUFFERS`) over a batch of statements in a single read-only verification pass and checks every plan against an `ExplainPolicy`, returning a `VetReport`.

### `VetReport` {#VetReport}

<!-- dorm:sig pgdorm.testing:VetReport -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class VetReport:
    checked: int
    skipped_allow_seq_scan: int
    violations: tuple[VetViolation, ...]
    plans: tuple[ExplainPlan, ...] = ()
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Aggregated result returned by `vet_plans(...)`, exposing `.ok`, `.plans`, `.violations`, and `.format_report()`.

### `VetViolation` {#VetViolation}

<!-- dorm:sig pgdorm.testing:VetViolation -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class VetViolation:
    index: int
    op_tag: str | None
    sql: str
    summary: str
    reasons: tuple[str, ...]
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Single planner policy failure recorded inside `VetReport.violations`, capturing the statement index, SQL, op tag, violation reason, and parsed `ExplainPlan`.

### `discover_queries` {#discover_queries}

<!-- dorm:sig pgdorm.testing:discover_queries -->
```python title="signature"
def discover_queries(module_or_pkg: ModuleType | str) -> tuple[DiscoveredQuery, ...]: ...
```

Used in: [SQL Branch Coverage](../guide/sql-branch-coverage.md)
<!-- /dorm:sig -->

Import a Python module or package recursively and return a deduplicated tuple of all public module-level `PreparedQuery` objects, `Executable` statement constants, and zero-argument synchronous query-builder functions whose return annotation names a `pgdorm` query type. Useful in dead-query CI gates alongside `include_unexecuted_prepared=True` and `inspect_coverage(...)`. See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

### `compile_query` {#compile_query}

<!-- dorm:sig pgdorm.testing:compile_query -->
```python title="signature"
compile_query = pgd.compile
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Re-export of `pgdorm.compile` for pure-unit compilation tests.

### `make_syrupy_extension` {#make_syrupy_extension}

<!-- dorm:sig pgdorm.testing:make_syrupy_extension -->
```python title="signature"
def make_syrupy_extension() -> type[object]: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Build a `syrupy` `AmberSnapshotExtension` subclass that deterministically serializes `Table`, `Range`, `Enum`, `UUID`, `datetime`, `ExplainPlan`, and `Trace` values and strips ephemeral schema prefixes.

### `normalize_sql_for_docs` {#normalize_sql_for_docs}

<!-- dorm:sig pgdorm.testing:normalize_sql_for_docs -->
```python title="signature"
def normalize_sql_for_docs(
    sql: str,
    *,
    extra_schema_patterns: Sequence[str] = (),
) -> str: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Strip ephemeral per-test schema prefixes (`"t_<hex>".`) and replace bare ephemeral names with `<schema>` for stable snapshots and documentation. Pass `extra_schema_patterns=(...)` to strip additional project-specific ephemeral schema regexes (such as `r"dorm_ro_[0-9a-f]+"`).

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
) -> _LazyPostgresContainer: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Construct a configured `testcontainers` PostgreSQL container (`driver=None`, defaulting to `PG18_IMAGE`).

#### Local PostgreSQL Provider Priority (`NativePgCluster` → `warm-docker` → `ephemeral-testcontainers`)

When running local test suites without an explicit `--dsn` / `PGDORM_TEST_DSN`, `pgdorm.testing` resolves PostgreSQL providers in order (overridable via `PGDORM_TEST_BACKEND=auto|native|docker`):

1. **`native` (`NativePgCluster`)**: Auto-discovers matching local `initdb` / `pg_ctl` / `postgres` binaries (including Homebrew `/opt/homebrew/opt/postgresql@19/bin` on macOS and `/usr/lib/postgresql/<major>/bin` on Linux), initializes a pre-bootstrapped template cluster once under `~/.cache/pgdorm/pgcluster-<major>/`, clones it per session via APFS `cp -c` (~15 ms on macOS) or `cp -a` on Linux, boots on an ephemeral loopback port in ~40–80 ms, shares across `pytest-xdist` workers via `FileLock` refcounts, and tears down cleanly on exit.
2. **`warm-docker`**: Reuses a labelled Docker container (`org.pgdorm.testing.pg=<major>`) unless `--pgdorm-fresh-container` or `PGDORM_FRESH_CONTAINER=1` is set.
3. **`ephemeral-testcontainers`**: Falls back to a fresh disposable container via `postgres_container(...)`.

Per-test cloning uses `CREATE DATABASE ... TEMPLATE ... STRATEGY = FILE_COPY` over a reused session `admin_pool`, and `make_db_fixtures(...)` supports opt-in `"template"`, `"reset"`, and `"rollback"` isolation modes for pure CRUD tests (failing fast if `CONCURRENTLY` or `LISTEN`/`NOTIFY` runs inside `"rollback"`).

### `inspect_coverage` {#inspect_coverage}

<!-- dorm:sig pgdorm.testing:inspect_coverage -->
```python title="signature"
inspect_coverage = SqlCoverageRecorder._inspect_coverage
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
    pool_mode: PoolMode = PoolMode.DIRECT,
    keep_on_failure: bool = False,
    check_leaks: bool = True,
) -> AsyncGenerator[TestDB]: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Per-test async context manager that provisions an isolated `TestDB` database (optionally from `template=`, with automatic schema fallback when `CREATE DATABASE` is restricted), runs `tables`/`setup`, checks for leaked connections on exit (`check_leaks=True`), and tears down the database unless `keep_on_failure=True`.

### `reset_tables` {#reset_tables}

<!-- dorm:sig pgdorm.testing:reset_tables -->
```python title="signature"
async def reset_tables(
    pool: Pool,
    *tables: _ResetItem,
    exclude: Sequence[_ResetItem] = (),
) -> list[str]: ...
```

Used in: [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Delete all rows from `tables` in reverse foreign-key dependency order inside a single 1-RTT transaction pipeline (skipping `TypeTable`, `read_only=True`, and `exclude=` tables, and nulling nullable self-FKs first). Returns the list of cleared table names.

### `sql_coverage` {#sql_coverage}

<!-- dorm:sig pgdorm.testing:sql_coverage -->
```python title="signature"
def sql_coverage(
    config: SqlCoverageConfig = _DEFAULT_SQL_COV_CONFIG,
) -> Generator[SqlCoverageRecorder]: ...
```

Used in: [Cookbook · Probing Complex & Migration SQL](../cookbook/probing_complex_and_migration_sql.md) · [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [SQL Branch Coverage](../guide/sql-branch-coverage.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Context manager that activates structural SQL AST branch coverage for queries executed inside the block. Supports `sources=` (package/path attribution filter), `omit=` (fnmatch exclusion globs), `include_internal=True`, `capture_probe_sql=True`, `root=`, `strict=True` (opt-in strict branch extraction including `GREATEST`/`LEAST` and schema checks), `include_unexecuted_prepared=True` (surface never-executed `PreparedQuery` definitions at 0% coverage), and `exact_counts=True` (disable the 100%-saturation probe fast path so per-branch hit counts remain exact). See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

#### Pytest Plugin Flags & `@pytest.mark.sql_cov`

The bundled `pytest11` plugin exposes `--pgdorm-sql-cov`, `--pgdorm-sql-cov-source`, `--pgdorm-sql-cov-omit` (fnmatch exclude globs, repeatable), `--pgdorm-sql-cov-fail-under`, `--pgdorm-sql-cov-fail-on-probe-error`, `--pgdorm-sql-cov-fail-on-unprobeable`, `--pgdorm-sql-cov-fail-on-stale-ack` (fails when `.allow_unprobeable(...)` marks a query that is now probeable), `--pgdorm-sql-cov-strict` (enables strict branch extraction including `GREATEST`/`LEAST` winner arms), `--pgdorm-sql-cov-exact-counts` (keeps running shadow probes past 100% saturation for exact hit counts), `--pgdorm-sql-cov-baseline`, `--pgdorm-sql-cov-fail-on-regression`, `--pgdorm-sql-cov-base-dir`, and `--pgdorm-sql-cov-report`.

Override per-test `sql_cov` fixture settings cleanly via `@pytest.mark.sql_cov(...)`, accepting any combination of `sources`, `omit`, `root`, `capture_probe_sql`, `strict`, `exact_counts`, `include_internal`, and `include_unexecuted_prepared`.

---

## `pgdorm.enums` — Strict `StrEnum` Option Namespace

All discrete ORM choices live under `pgd.enums` (`pgdorm.enums`) and are re-exported from `pgdorm.typing`. Bare string literals are rejected both statically and at runtime.

### `enums` {#enums}

<!-- dorm:sig pgdorm:enums -->
```python title="signature"
from pgdorm import enums
```

Used in: [Ch. 8 — The 3 AM Task Board](../story/08_transactions_locks_queue.md) · [Ch. 11 — The Morning Revenue Digest](../story/11_analytics_revenue_report.md) · [Ch. 12 — Mapping the Empire](../story/12_hierarchy_regions_cte.md) · [Renovations Ch. 1 — Opening the Blueprints](../migrations/01_blueprints_and_sync.md) · +20 more
<!-- /dorm:sig -->

Submodule namespace exposing all strict ORM `StrEnum` option types (`pgd.enums.OnDelete.CASCADE`, `pgd.enums.PoolMode.TRANSACTION`, `pgd.enums.IsolationLevel.SERIALIZABLE`, etc.).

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

Closed set of PostgreSQL `extract(field FROM ...)` field names accepted by `pgd.extract(...)`.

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

Generated column storage mode (`VIRTUAL` or `STORED`) accepted by `pgd.generated(...)`.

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
    INCLUDE_CHILDREN = "include_children"
    SEEK_CURSOR = "seek_cursor"
    OPTIMISTIC_LOCK = "optimistic_lock"
    GREATEST_LEAST_ARG = "greatest_least_arg"
    LIMIT_OFFSET = "limit_offset"
    DISTINCT_OUTCOME = "distinct_outcome"
    ARRAY_PRED_OUTCOME = "array_pred_outcome"
```
<!-- /dorm:sig -->

Structural SQL AST branch taxonomy (17 variants across `WHERE`, `HAVING`, `FILTER`, `CASE`, `COALESCE`, `NULLIF`, outer joins, set ops, recursive CTEs, DML, `ON CONFLICT`, and `MERGE`). See [SQL Branch Coverage](../guide/sql-branch-coverage.md).

## SQL Coverage Reporting

### `SqlReportTargets` {#SqlReportTargets}

<!-- dorm:sig pgdorm.typing:SqlReportTargets -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class SqlReportTargets:
    show_term: bool
    show_missing: bool
    json_paths: tuple[Path, ...] = ()
    lcov_paths: tuple[Path, ...] = ()
    cobertura_paths: tuple[Path, ...] = ()
    codequality_paths: tuple[Path, ...] = ()
    probes_paths: tuple[Path, ...] = ()
```
<!-- /dorm:sig -->

Parsed SQL coverage output destinations (`term`, `term-missing`, `json:`, `lcov:`, `cobertura:`, `codequality:`, `probes:`) for the pytest plugin.


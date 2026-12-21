# Runtime & Pool

The `pgdorm` runtime executes compiled queries over a Tokio PostgreSQL v3 binary wire pool with 1-RTT pipelining, prepared statement caching, direct wire JSON transcoding, and structured diagnostics.

See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md), [Pipelining, Prepared & Streaming](../story/10_pipelining_prepared_stream.md), and [Web API & Telemetry](../story/18_web_api_and_telemetry.md).

---

## Pools & Connections

### `PoolConfig` {#PoolConfig}

<!-- dorm:sig pgdorm:PoolConfig -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PoolConfig:
    acquire_timeout: float | timedelta | None = 30.0
    max_waiting: int | None = None
    max_queries: int | None = None
    max_lifetime: float | timedelta | None = None
    idle_timeout: float | timedelta | None = None
    test_before_acquire: bool = False
    prepared_statements: bool = True
    prepare_threshold: int = 1
    application_name: str | None = None
    after_connect: Callable[[Connection], Awaitable[None]] | None = None
    password: str | Callable[[], str | Awaitable[str]] | None = None
    oauth_token: str | Callable[[], str | Awaitable[str]] | None = None
```

Used in: [Ch. 18 — The Booking Desk API](../story/18_web_api_and_telemetry.md)
<!-- /dorm:sig -->

Immutable connection-pool tuning and authentication configuration (`min_size`, `acquire_timeout`, `idle_timeout`, `max_lifetime`, `max_queries`, `max_waiting`, `prepare_threshold`, `application_name`, `password`, `oauth_token`, `after_connect`, `test_before_acquire`) passed via `config=` to `Pool.connect()` and `ReadPool.connect()`.

- **`oauth_token`**: Static bearer token or zero-argument sync/async callback supplying a fresh token per physical connection for PostgreSQL `OAUTHBEARER` SASL authentication (RFC 7628). Rejects `oauth_*` libpq DSN query parameters with a hint pointing to `PoolConfig(oauth_token=...)`.
- **Unix & Linux abstract Unix sockets**: Pass filesystem socket directories (`?host=/var/run/postgresql&port=5432`) or Linux abstract Unix socket namespaces prefixed with `@` (`?host=@/path` or `?host=@`), resolving `.s.PGSQL.<port>` automatically.

See [Cloud & Managed Postgres](../guide/cloud-postgres.md).

### `Pool` {#Pool}

<!-- dorm:sig pgdorm:Pool -->
```python title="signature"
class Pool(_WriteExecutor, ReadPool):
    def read_only(self) -> ReadPool: ...
    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> ScopedPool: ...
    async def create_database(self, name: str, *, template: str | None = None) -> None: ...
    async def drop_database(
        self, name: str, *, if_exists: bool = True, force: bool = False
    ) -> None: ...
    async def create_schema(self, name: str, *, if_not_exists: bool = True) -> None: ...
    async def drop_schema(
        self, name: str, *, if_exists: bool = True, cascade: bool = False
    ) -> None: ...
    async def drop_all(self, *tables: RegistryItem, cascade: bool = False) -> list[str]: ...
    async def create_all(self, *tables: RegistryItem) -> list[str]: ...
    async def simulate_scale(
        self,
        table: type[Table],
        *,
        relpages: int,
        reltuples: float,
    ) -> None: ...
    async def create_partition(
        self,
        parent: type[Table],
        *,
        name: str,
        bounds: PartitionBounds,
        if_not_exists: bool = True,
    ) -> str: ...
    async def create_partitions(
        self,
        parent: type[Table],
        specs: Sequence[tuple[str, PartitionBounds]],
        *,
        if_not_exists: bool = False,
    ) -> list[str]: ...
    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds,
    ) -> str: ...
    async def detach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        concurrently: bool = True,
        finalize: bool = False,
    ) -> str: ...
    @overload
    def listen(
        self,
        channel: str,
        *extra_channels: str,
        into: None = None,
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[str]]: ...
    @overload
    def listen[T](
        self,
        channel: str,
        *extra_channels: str,
        into: type[T],
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[T]]: ...
    def pipeline(self) -> AbstractAsyncContextManager[Pipeline]: ...
    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[False] = False,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[Transaction]: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: bool,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        options: TxOptions | None = None,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> R: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        options: TxOptions | None = None,
        read_only: Literal[False] = False,
        role: Role | None = None,
    ) -> R: ...
    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]: ...
    async def one[RetT](self, stmt: Executable[RetT]) -> RetT: ...
    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None: ...
    async def scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> T: ...
    async def scalar_or_none[T](self, target: Expr[T] | Executable[tuple[T]]) -> T | None: ...
    async def scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]: ...
    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes: ...
    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
    async def notify(self, channel: str, payload: NotifyPayload = "") -> None: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...
    @overload
    async def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT], tag: str | None = None
    ) -> OutT: ...
    @overload
    async def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, OutT](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...
    @overload
    async def update[T: Table](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, OutT](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...
    @overload
    async def update[T: Table, V](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, V, OutT](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...
    async def insert_many[T: Table](self, rows: Sequence[T]) -> list[T]: ...
    @overload
    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        by_name: Literal[False] = False,
    ) -> int: ...
    @overload
    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
    ) -> int: ...
    async def update_versioned[T: Table](self, instance: T, patch: Patch[T]) -> T: ...
    def compile(self, stmt: Executable[object]) -> CompiledQuery: ...
    @overload
    async def get[T: Table](self, table: type[T], pk_value: PgKeyValue) -> T | None: ...
    @overload
    async def get[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> T | None: ...
    @overload
    async def exists(self, stmt: Select[object], /) -> bool: ...
    @overload
    async def exists[T: Table](self, table: type[T], pk_value: PgKeyValue, /) -> bool: ...
    @overload
    async def exists[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> bool: ...
    def stream[RetT](self, stmt: ReadQuery[RetT], *, batch_size: int = 1000) -> RowStream[RetT]: ...
```

Used in: [Ch. 1 — First Check-In](../story/01_hello_dorm.md) · [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 4 — A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md) · +45 more
<!-- /dorm:sig -->

Async PostgreSQL connection pool backed by Tokio. Supports `async with await Pool.connect(...) as pool:`.

- **`pool_mode=pg.enums.PoolMode.TRANSACTION`**: Enables PgBouncer transaction-pooling hygiene (omits startup `options`, injects `set_config('search_path', ..., true)` inside transactions, rejects `temp=pg.enums.OnCommit.DELETE_ROWS`).
- **`one` / `one_or_none`**: Raise `NoResultError` (for `one`) or `MultipleResultsError` (for both).
- **`retry_transaction`**: Retries `RetryablePgError` (`40001`, `40P01`) with exponential backoff up to `max_attempts`.
- **Unified caller-relative `stmt_index`**: When any multi-statement batch fails on `Pool`, `Transaction`, or a `Pipeline` (including under `--pgdorm-sql-cov` shadow probing), `PostgresError.stmt_index` reports the 0-based index of the caller's failing statement — invisible `BEGIN`, `set_config`, `SAVEPOINT`, and coverage-probe frames never shift the index, and single-statement calls always report `stmt_index=None`.

### `ReadPool` {#ReadPool}

<!-- dorm:sig pgdorm.typing:ReadPool -->
```python title="signature"
class ReadPool(_ReadExecutor):
    @classmethod
    async def connect(
        cls,
        dsn: str,
        *,
        max_size: int = 8,
        search_path: str | Sequence[str] | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
        prepared_statements: bool = True,
        telemetry: TelemetryHook | None = None,
        config: PoolConfig | None = None,
    ) -> Self: ...
    def set_telemetry(self, hook: TelemetryHook | None) -> None: ...
    def stats(self) -> PoolStats: ...
    @property
    def server_version(self) -> str: ...
    @property
    def server_version_num(self) -> int: ...
    @property
    def is_pg19(self) -> bool: ...
    @property
    def tls_active(self) -> bool: ...
    @property
    def channel_binding(self) -> bool: ...
    @property
    def pool_mode(self) -> PoolMode: ...
    @property
    def search_path(self) -> str | None: ...
    @property
    def prepared_statements(self) -> bool: ...
    def drain(self) -> None: ...
    async def close(self) -> None: ...
    def pipeline(self) -> AbstractAsyncContextManager[ReadPipeline]: ...
    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan: ...
    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> ScopedReadPool: ...
    def read_transaction(
        self,
        options: TxOptions | None = None,
        *,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...
    def trace(self) -> AbstractAsyncContextManager[Trace]: ...
    def compile(self, stmt: Executable[object]) -> CompiledQuery: ...
    async def all[RetT](self, stmt: ReadQuery[RetT]) -> list[RetT]: ...
    async def one[RetT](self, stmt: ReadQuery[RetT]) -> RetT: ...
    async def one_or_none[RetT](self, stmt: ReadQuery[RetT]) -> RetT | None: ...
    async def scalar[T](self, target: Expr[T] | ReadQuery[tuple[T]]) -> T: ...
    async def scalar_or_none[T](self, target: Expr[T] | ReadQuery[tuple[T]]) -> T | None: ...
    async def scalars[T](self, stmt: ReadQuery[tuple[T]]) -> list[T]: ...
    @overload
    async def get[T: Table](self, table: type[T], pk_value: PgKeyValue) -> T | None: ...
    @overload
    async def get[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> T | None: ...
    @overload
    async def exists(self, stmt: Select[object], /) -> bool: ...
    @overload
    async def exists[T: Table](self, table: type[T], pk_value: PgKeyValue, /) -> bool: ...
    @overload
    async def exists[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> bool: ...
    def stream[RetT](self, stmt: ReadQuery[RetT], *, batch_size: int = 1000) -> RowStream[RetT]: ...
    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
```
<!-- /dorm:sig -->

Read-only view returned by `Pool.read_only()`. Statically restricts execution to `ReadQuery[RetT]` statements (type checkers reject `Insert`, `Update`, `Delete`, and `Merge`).

### `ScopedPool` {#ScopedPool}

<!-- dorm:sig pgdorm:ScopedPool -->
```python title="signature"
class ScopedPool(_WriteExecutor, ScopedReadPool):
    def read_only(self) -> ScopedReadPool: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
    async def notify(self, channel: str, payload: NotifyPayload = "") -> None: ...
    def pipeline(self) -> AbstractAsyncContextManager[Pipeline]: ...
    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[True],
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[False] = False,
    ) -> AbstractAsyncContextManager[Transaction]: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: bool,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        options: TxOptions | None = None,
        read_only: Literal[True],
    ) -> R: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        options: TxOptions | None = None,
        read_only: Literal[False] = False,
    ) -> R: ...
    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]: ...
    async def one[RetT](self, stmt: Executable[RetT]) -> RetT: ...
    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None: ...
    async def scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> T: ...
    async def scalar_or_none[T](self, target: Expr[T] | Executable[tuple[T]]) -> T | None: ...
    async def scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]: ...
    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes: ...
    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...
    @overload
    async def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT], tag: str | None = None
    ) -> OutT: ...
    @overload
    async def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, OutT](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...
    @overload
    async def update[T: Table](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, OutT](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...
    @overload
    async def update[T: Table, V](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, V, OutT](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...
    async def insert_many[T: Table](self, rows: Sequence[T]) -> list[T]: ...
    @overload
    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        by_name: Literal[False] = False,
    ) -> int: ...
    @overload
    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
    ) -> int: ...
    async def update_versioned[T: Table](self, instance: T, patch: Patch[T]) -> T: ...
    def compile(self, stmt: Executable[object]) -> CompiledQuery: ...
    @overload
    async def get[T: Table](self, table: type[T], pk_value: PgKeyValue) -> T | None: ...
    @overload
    async def get[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> T | None: ...
    @overload
    async def exists(self, stmt: Select[object], /) -> bool: ...
    @overload
    async def exists[T: Table](self, table: type[T], pk_value: PgKeyValue, /) -> bool: ...
    @overload
    async def exists[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> bool: ...
    def stream[RetT](self, stmt: ReadQuery[RetT], *, batch_size: int = 1000) -> RowStream[RetT]: ...
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Zero-cost, PgBouncer-safe read-write pool view returned by `Pool.as_role(role, local_settings=...)`. Fuses `BEGIN`, `set_config('role', ..., true)`, transaction-local settings, query, and `COMMIT` into 1 RTT. See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `ScopedReadPool` {#ScopedReadPool}

<!-- dorm:sig pgdorm:ScopedReadPool -->
```python title="signature"
class ScopedReadPool(_ReadExecutor):
    @property
    def role(self) -> Role: ...
    @property
    def pool_mode(self) -> PoolMode: ...
    @property
    def local_settings(self) -> frozendict[str, str]: ...
    def read_transaction(
        self,
        options: TxOptions | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...
    def pipeline(self) -> AbstractAsyncContextManager[ReadPipeline]: ...
    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan: ...
    def trace(self) -> AbstractAsyncContextManager[Trace]: ...
    def compile(self, stmt: Executable[object]) -> CompiledQuery: ...
    async def all[RetT](self, stmt: ReadQuery[RetT]) -> list[RetT]: ...
    async def one[RetT](self, stmt: ReadQuery[RetT]) -> RetT: ...
    async def one_or_none[RetT](self, stmt: ReadQuery[RetT]) -> RetT | None: ...
    async def scalar[T](self, target: Expr[T] | ReadQuery[tuple[T]]) -> T: ...
    async def scalar_or_none[T](self, target: Expr[T] | ReadQuery[tuple[T]]) -> T | None: ...
    async def scalars[T](self, stmt: ReadQuery[tuple[T]]) -> list[T]: ...
    @overload
    async def get[T: Table](self, table: type[T], pk_value: PgKeyValue) -> T | None: ...
    @overload
    async def get[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> T | None: ...
    @overload
    async def exists(self, stmt: Select[object], /) -> bool: ...
    @overload
    async def exists[T: Table](self, table: type[T], pk_value: PgKeyValue, /) -> bool: ...
    @overload
    async def exists[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> bool: ...
    def stream[RetT](self, stmt: ReadQuery[RetT], *, batch_size: int = 1000) -> RowStream[RetT]: ...
    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Zero-cost, PgBouncer-safe read-only pool view returned by `ReadPool.as_role(...)` or `ScopedPool.read_only()`. Statically enforces read-only queries under a declarative `pg.Role` in 1 RTT. See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `PoolMode` {#PoolMode}

<!-- dorm:sig pgdorm.typing:PoolMode -->
```python title="signature"
class PoolMode(StrEnum):
    DIRECT = "direct"
    TRANSACTION = "transaction"
```
<!-- /dorm:sig -->

Connection pooling mode: `"direct"` (default, direct PostgreSQL or session pooler) or `"transaction"` (PgBouncer / Supavisor transaction pooling). See [Cloud Postgres](../guide/cloud-postgres.md).

### `PoolStats` {#PoolStats}

<!-- dorm:sig pgdorm.typing:PoolStats -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PoolStats:
    max_size: int
    connections_idle: int
    connections_in_use: int
    connections_opened: int
    connections_closed: int
    queries_executed: int
    rtts_total: int
    prepared_hits: int
    prepared_misses: int
    errors_total: int
    acquire_wait_us_total: int
```
<!-- /dorm:sig -->

Point-in-time snapshot of pool capacity, active/idle connections, waiter queue depth, and prepared statement cache size returned by `Pool.stats()`.

### `Connection` {#Connection}

<!-- dorm:sig pgdorm.typing:Connection -->
```python title="signature"
class Connection:
    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
    async def set_config(self, setting: str, value: str) -> None: ...
```
<!-- /dorm:sig -->

Dedicated session wrapper passed to `Pool.connect(..., config=pg.PoolConfig(after_connect=...))` for per-connection initialization.

### `DualPool` {#DualPool}

<!-- dorm:sig pgdorm:DualPool -->
```python title="signature"
class DualPool(_DualPoolDirectMixin):
    @classmethod
    async def connect(
        cls,
        tx_dsn: str,
        direct_dsn: str,
        *,
        tx_config: PoolConfig | None = None,
        direct_config: PoolConfig | None = None,
        search_path: str | Sequence[str] | None = None,
        telemetry: TelemetryHook | None = None,
        tx_max_size: int = 8,
        direct_max_size: int = 4,
    ) -> Self: ...
    @property
    def tx(self) -> Pool: ...
    @property
    def direct(self) -> Pool: ...
    def drain(self) -> None: ...
    async def close(self) -> None: ...
    def stats(self) -> DualPoolStats: ...
    def set_telemetry(self, hook: TelemetryHook | None) -> None: ...
    def compile(self, stmt: Executable[object]) -> CompiledQuery: ...
    async def one[RetT](self, stmt: Executable[RetT]) -> RetT: ...
    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None: ...
    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]: ...
    async def scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> T: ...
    async def scalar_or_none[T](self, target: Expr[T] | Executable[tuple[T]]) -> T | None: ...
    async def scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]: ...
    @overload
    async def get[T: Table](self, table: type[T], pk_value: PgKeyValue) -> T | None: ...
    @overload
    async def get[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> T | None: ...
    @overload
    async def exists(self, stmt: Select[object], /) -> bool: ...
    @overload
    async def exists[T: Table](self, table: type[T], pk_value: PgKeyValue, /) -> bool: ...
    @overload
    async def exists[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> bool: ...
    def stream[RetT](self, stmt: ReadQuery[RetT], *, batch_size: int = 1000) -> RowStream[RetT]: ...
    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes: ...
    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
    async def notify(self, channel: str, payload: NotifyPayload = "") -> None: ...
    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...
    @overload
    async def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT], tag: str | None = None
    ) -> OutT: ...
    async def insert_many[T: Table](self, rows: Sequence[T]) -> list[T]: ...
    @overload
    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        by_name: Literal[False] = False,
    ) -> int: ...
    @overload
    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
    ) -> int: ...
    @overload
    async def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, OutT](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...
    @overload
    async def update[T: Table](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, OutT](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...
    @overload
    async def update[T: Table, V](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, V, OutT](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...
    async def update_versioned[T: Table](self, instance: T, patch: Patch[T]) -> T: ...
    def read_only(self) -> ReadPool: ...
    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> ScopedPool: ...
    def pipeline(self) -> AbstractAsyncContextManager[Pipeline]: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[False] = False,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[Transaction]: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: bool,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...
    def read_transaction(
        self,
        options: TxOptions | None = None,
        *,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        options: TxOptions | None = None,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> R: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy = _DEFAULT_RETRY,
        options: TxOptions | None = None,
        read_only: Literal[False] = False,
        role: Role | None = None,
    ) -> R: ...
    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan: ...
    def trace(self) -> AbstractAsyncContextManager[Trace]: ...
    @property
    def server_version(self) -> str: ...
    @property
    def server_version_num(self) -> int: ...
    @property
    def is_pg19(self) -> bool: ...
    @property
    def tls_active(self) -> bool: ...
    @property
    def channel_binding(self) -> bool: ...
    @property
    def search_path(self) -> str | None: ...
    @property
    def prepared_statements(self) -> bool: ...
    @overload
    def listen(
        self,
        channel: str,
        *extra_channels: str,
        into: None = None,
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[str]]: ...
    @overload
    def listen[T](
        self,
        channel: str,
        *extra_channels: str,
        into: type[T],
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[T]]: ...
    async def create_database(self, name: str, *, template: str | None = None) -> None: ...
    async def drop_database(
        self, name: str, *, if_exists: bool = True, force: bool = False
    ) -> None: ...
    async def create_schema(self, name: str, *, if_not_exists: bool = True) -> None: ...
    async def drop_schema(
        self, name: str, *, if_exists: bool = True, cascade: bool = False
    ) -> None: ...
    async def create_all(self, *tables: RegistryItem) -> list[str]: ...
    async def drop_all(self, *tables: RegistryItem, cascade: bool = False) -> list[str]: ...
    async def simulate_scale(
        self,
        table: type[Table],
        *,
        relpages: int,
        reltuples: float,
    ) -> None: ...
    async def create_partition(
        self,
        parent: type[Table],
        *,
        name: str,
        bounds: PartitionBounds,
        if_not_exists: bool = True,
    ) -> str: ...
    async def create_partitions(
        self,
        parent: type[Table],
        specs: Sequence[tuple[str, PartitionBounds]],
        *,
        if_not_exists: bool = False,
    ) -> list[str]: ...
    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds,
    ) -> str: ...
    async def detach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        concurrently: bool = True,
        finalize: bool = False,
    ) -> str: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Paired connection pool manager for PgBouncer and transaction-pooler deployments: opens `tx` (`PoolMode.TRANSACTION`) for everyday request queries and `direct` (`PoolMode.DIRECT`) for `LISTEN`/`NOTIFY`, advisory locks, `pg.doctor(...)`, and migrations. See [Production Apps & Wiring](../guide/production-apps.md#pgbouncer-deployments-pgdualpool).

### `DualPoolStats` {#DualPoolStats}

<!-- dorm:sig pgdorm.typing:DualPoolStats -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DualPoolStats:
    tx: PoolStats
    direct: PoolStats
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Combined `PoolStats` snapshot returned by `DualPool.stats()`, exposing separate `.tx` and `.direct` pool counters.

### `RetryPolicy` {#RetryPolicy}

<!-- dorm:sig pgdorm:RetryPolicy -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float | timedelta = 0.05
    max_delay: float | timedelta = 1.0
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Immutable retry and exponential-backoff configuration (`max_attempts`, `base_delay`, `max_delay`) passed to `Pool.retry_transaction(..., retry=pg.RetryPolicy(...))` for transient PostgreSQL `40001` / `40P01` failures. See [House Rules & Error Fixes](../guide/house-rules-and-errors.md).

### `TxOptions` {#TxOptions}

<!-- dorm:sig pgdorm:TxOptions -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TxOptions:
    isolation: IsolationLevel | None = None
    read_only: bool = False
    deferrable: bool = False
    local_settings: LocalSettings | None = None
    max_savepoints: int = 64
    role: Role | None = None
```

Used in: [Ch. 8 — The 3 AM Task Board](../story/08_transactions_locks_queue.md) · [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md) · [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Immutable transaction configuration (`isolation`, `read_only`, `deferrable`, `local_settings`, `max_savepoints`, `role`) passed to `Pool.transaction(...)`, `Pool.read_transaction(...)`, and `Pool.retry_transaction(...)`. See [Multitenancy & RLS](../story/14_multitenancy_rls.md).

### `ExplainOptions` {#ExplainOptions}

<!-- dorm:sig pgdorm:ExplainOptions -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ExplainOptions:
    disable_seqscan: bool = True
    analyze: bool = False
    buffers: bool = False
    generic_plan: bool = False
    local_settings: LocalSettings | None = None
    role: Role | None = None
```

Used in: [Ch. 4 — A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md) · [Ch. 6 — No Double Bookings](../story/06_temporal_bookings.md) · [Ch. 9 — The Endless Guest List](../story/09_keyset_pagination_plans.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Immutable `EXPLAIN` configuration (`disable_seqscan=True`, `analyze=False`, `buffers=False`, `generic_plan=False`, `local_settings=None`, `role=None`) passed to `Pool.explain(...)` and `ReadTransaction.explain(...)`. See [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

### `StageOptions` {#StageOptions}

<!-- dorm:sig pgdorm:StageOptions -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class StageOptions:
    index_on: Sequence[ColBase] = ()
    analyze: bool = True
    by_name: bool = False
    exclude: Sequence[ColBase | str] = ()
```

Used in: [Ch. 13 — The Nightly Feed](../story/13_staging_and_merge_import.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md)
<!-- /dorm:sig -->

Immutable ephemeral staging configuration (`index_on=()`, `analyze=True`, `by_name=False`, `exclude=()`) passed to `Pipeline.stage(...)` for 1-RTT `pg_temp` bulk staging. See [Staging & MERGE Import](../story/13_staging_and_merge_import.md).

---

## Transactions & Pipelining

### `Transaction` {#Transaction}

<!-- dorm:sig pgdorm:Transaction -->
```python title="signature"
class Transaction(_WriteExecutor, ReadTransaction):
    def on_commit(self, callback: Callable[[], object]) -> None: ...
    async def advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> None: ...
    async def try_advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> bool: ...
    async def create_partitions(
        self,
        parent: type[Table],
        specs: Sequence[tuple[str, PartitionBounds]],
        *,
        if_not_exists: bool = False,
    ) -> list[str]: ...
    async def lock(
        self,
        *tables: type[Table],
        mode: TableLockMode,
        timeout: float | timedelta | None = None,
        nowait: bool = False,
        reason: str | None = None,
    ) -> None: ...
    async def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        options: StageOptions = _DEFAULT_STAGE_OPTIONS,
    ) -> None: ...
    async def iterate_keyed[T: Table](
        self,
        state_table: type[T],
        *,
        seed: KeyedSeed | None = None,
        step: KeyedStepInput[T],
        max_rounds: int = 64,
    ) -> KeyedFixpointResult[T]: ...
    def pipeline(self, *, commit: bool = False) -> AbstractAsyncContextManager[Pipeline]: ...
    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan: ...
    async def savepoint(self) -> AsyncGenerator[str]: ...
    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]: ...
    async def one[RetT](self, stmt: Executable[RetT]) -> RetT: ...
    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None: ...
    async def scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> T: ...
    async def scalar_or_none[T](self, target: Expr[T] | Executable[tuple[T]]) -> T | None: ...
    async def scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]: ...
    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes: ...
    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
    async def notify(self, channel: str, payload: NotifyPayload = "") -> None: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...
    @overload
    async def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT], tag: str | None = None
    ) -> OutT: ...
    @overload
    async def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, OutT](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...
    @overload
    async def update[T: Table](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, OutT](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...
    @overload
    async def update[T: Table, V](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, V, OutT](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...
    async def insert_many[T: Table](self, rows: Sequence[T]) -> list[T]: ...
    @overload
    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        by_name: Literal[False] = False,
    ) -> int: ...
    @overload
    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
    ) -> int: ...
    async def update_versioned[T: Table](self, instance: T, patch: Patch[T]) -> T: ...
    def compile(self, stmt: Executable[object]) -> CompiledQuery: ...
    @overload
    async def get[T: Table](self, table: type[T], pk_value: PgKeyValue) -> T | None: ...
    @overload
    async def get[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> T | None: ...
    @overload
    async def exists(self, stmt: Select[object], /) -> bool: ...
    @overload
    async def exists[T: Table](self, table: type[T], pk_value: PgKeyValue, /) -> bool: ...
    @overload
    async def exists[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> bool: ...
    def stream[RetT](self, stmt: ReadQuery[RetT], *, batch_size: int = 1000) -> RowStream[RetT]: ...
```

Used in: [Ch. 8 — The 3 AM Task Board](../story/08_transactions_locks_queue.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · +1 more
<!-- /dorm:sig -->

Active read-write transaction context returned by `async with pool.transaction() as tx:`. Fuses lazy `BEGIN`, `local_settings` (`set_config(..., true)`), and `COMMIT` into minimal round-trips. Enforces `max_savepoints` (`SubtransactionLimitError`).

- **`tx.iterate_keyed(state_table, *, seed=..., step=..., max_rounds=64)`**: Executes pure-SQL keyed fixpoint recursion (`USING KEY` semantics) inside a keyed `pg_temp` table (`temp=pg.enums.OnCommit.DROP` with at least one `pg.pk()` column). Runs fused 1-RTT pipeline rounds until every DML statement targeting `state_table` reports `rows_affected == 0`, returning a `KeyedFixpointResult`. Under `PoolMode.TRANSACTION` (PgBouncer), `state_table` must use `temp=pg.enums.OnCommit.DROP` (rejects `OnCommit.DELETE_ROWS` with `QueryBuildError`). Re-running with a non-`None` `seed` in the same transaction resets `state_table` automatically; pass `seed=None` to continue from pre-staged rows. Raises `QueryBuildError` if convergence is not reached within `max_rounds`. See [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md).

### `KeyedFixpointResult` {#KeyedFixpointResult}

<!-- dorm:sig pgdorm.typing:KeyedFixpointResult -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class KeyedFixpointResult[T: Table]:
    table: type[T]
    rounds: int
    total_updates: int
    row_count: int
```
<!-- /dorm:sig -->

Convergence summary returned by `Transaction.iterate_keyed(...)`, exposing the keyed `pg_temp` `table`, executed `rounds`, cumulative `total_updates` across tracked state-table DML statements, and final `row_count`.

### `ReadTransaction` {#ReadTransaction}

<!-- dorm:sig pgdorm.typing:ReadTransaction -->
```python title="signature"
class ReadTransaction(_ReadExecutor):
    @property
    def search_path(self) -> str | None: ...
    def pipeline(self, *, commit: bool = False) -> AbstractAsyncContextManager[ReadPipeline]: ...
    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions = _DEFAULT_EXPLAIN_OPTIONS,
    ) -> ExplainPlan: ...
    def compile(self, stmt: Executable[object]) -> CompiledQuery: ...
    async def all[RetT](self, stmt: ReadQuery[RetT]) -> list[RetT]: ...
    async def one[RetT](self, stmt: ReadQuery[RetT]) -> RetT: ...
    async def one_or_none[RetT](self, stmt: ReadQuery[RetT]) -> RetT | None: ...
    async def scalar[T](self, target: Expr[T] | ReadQuery[tuple[T]]) -> T: ...
    async def scalar_or_none[T](self, target: Expr[T] | ReadQuery[tuple[T]]) -> T | None: ...
    async def scalars[T](self, stmt: ReadQuery[tuple[T]]) -> list[T]: ...
    @overload
    async def get[T: Table](self, table: type[T], pk_value: PgKeyValue) -> T | None: ...
    @overload
    async def get[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> T | None: ...
    @overload
    async def exists(self, stmt: Select[object], /) -> bool: ...
    @overload
    async def exists[T: Table](self, table: type[T], pk_value: PgKeyValue, /) -> bool: ...
    @overload
    async def exists[T: Table, V](self, col: BoundCol[T, V], value: V, /) -> bool: ...
    def stream[RetT](self, stmt: ReadQuery[RetT], *, batch_size: int = 1000) -> RowStream[RetT]: ...
    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
```
<!-- /dorm:sig -->

Read-only transaction context returned by `pool.read_transaction(...)` or `pool.transaction(read_only=True)`. Statically restricts execution to `ReadQuery[RetT]`.

### `IsolationLevel` {#IsolationLevel}

<!-- dorm:sig pgdorm.typing:IsolationLevel -->
```python title="signature"
class IsolationLevel(StrEnum):
    READ_COMMITTED = "read_committed"
    REPEATABLE_READ = "repeatable_read"
    SERIALIZABLE = "serializable"
```
<!-- /dorm:sig -->

PostgreSQL transaction isolation level configured on `pg.TxOptions(isolation=...)` and passed to `Pool.transaction(...)` and `Pool.retry_transaction(...)`.

### `TableLockMode` {#TableLockMode}

<!-- dorm:sig pgdorm.typing:TableLockMode -->
```python title="signature"
class TableLockMode(StrEnum):
    ACCESS_SHARE = "access_share"
    ROW_SHARE = "row_share"
    ROW_EXCLUSIVE = "row_exclusive"
    SHARE_UPDATE_EXCLUSIVE = "share_update_exclusive"
    SHARE = "share"
    SHARE_ROW_EXCLUSIVE = "share_row_exclusive"
    EXCLUSIVE = "exclusive"
    ACCESS_EXCLUSIVE = "access_exclusive"
```
<!-- /dorm:sig -->

PostgreSQL table lock mode passed to `Transaction.lock(...)` and `Pipeline.lock(...)`. Always pair with `timeout=` or `nowait=True`; `ACCESS_EXCLUSIVE` also requires `reason=...`.

### `Pipeline` {#Pipeline}

<!-- dorm:sig pgdorm.typing:Pipeline -->
```python title="signature"
class Pipeline(ReadPipeline):
    def add[RetT](self, stmt: Executable[RetT]) -> PipeHandle[RetT]: ...
    def scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> PipeHandle[T]: ...
    @overload
    def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> PipeHandle[T]: ...
    @overload
    def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT], tag: str | None = None
    ) -> PipeHandle[OutT]: ...
    @overload
    def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...
    @overload
    def update[T: Table, OutT](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: type[OutT],
        tag: str | None = None,
    ) -> PipeHandle[OutT]: ...
    @overload
    def update[T: Table](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...
    @overload
    def update[T: Table, OutT](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[OutT],
        tag: str | None = None,
    ) -> PipeHandle[OutT]: ...
    @overload
    def update[T: Table, V](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...
    @overload
    def update[T: Table, V, OutT](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[OutT],
        tag: str | None = None,
    ) -> PipeHandle[OutT]: ...
    def advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> None: ...
    def notify(self, channel: str, payload: NotifyPayload = "") -> None: ...
    def lock(
        self,
        *tables: type[Table],
        mode: TableLockMode,
        timeout: float | timedelta | None = None,
        nowait: bool = False,
        reason: str | None = None,
    ) -> None: ...
    def stage[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        options: StageOptions = _DEFAULT_STAGE_OPTIONS,
    ) -> None: ...
```
<!-- /dorm:sig -->

Batches multiple statements into a single PostgreSQL v3 `Sync` flush (1 RTT). Statements queued via `pipe.add(...)` resolve when the `async with pool.pipeline() as pipe:` block exits. See [Pipelining, Prepared & Streaming](../story/10_pipelining_prepared_stream.md).

### `PipeHandle` {#PipeHandle}

<!-- dorm:sig pgdorm.typing:PipeHandle -->
```python title="signature"
class PipeHandle[RetT]:
    def all(self) -> list[RetT]: ...
    def one(self) -> RetT: ...
    def one_or_none(self) -> RetT | None: ...
    @overload
    def scalar[S](self: PipeHandle[tuple[S]]) -> S: ...
    @overload
    def scalar(self) -> RetT: ...
    @overload
    def scalar_or_none[S](self: PipeHandle[tuple[S]]) -> S | None: ...
    @overload
    def scalar_or_none(self) -> RetT | None: ...
    @overload
    def scalars[S](self: PipeHandle[tuple[S]]) -> list[S]: ...
    @overload
    def scalars(self) -> list[RetT]: ...
    @property
    def rows_affected(self) -> int: ...
```
<!-- /dorm:sig -->

Future-like result handle returned by `Pipeline.add(...)`. Read its hydrated rows after the `pipeline()` context manager completes.

---

## Streaming

### `RowStream` {#RowStream}

<!-- dorm:sig pgdorm.typing:RowStream -->
```python title="signature"
class RowStream[RetT](AsyncIterator[list[RetT]]):
    async def aclose(self) -> None: ...
```
<!-- /dorm:sig -->

Async iterator returned by `Pool.stream(...)`, fetching rows in server-side portal batches (`batch_size`) without buffering the entire result set in memory.

## LISTEN / NOTIFY

### `Listener` {#Listener}

<!-- dorm:sig pgdorm.typing:Listener -->
```python title="signature"
class Listener[T = str]:
    async def recv(
        self,
        *,
        timeout: float | timedelta | None = None,
    ) -> Notification[T] | None: ...
    async def listen(self, channel: str) -> None: ...
    async def unlisten(self, channel: str) -> None: ...
    async def unlisten_all(self) -> None: ...
    async def close(self) -> None: ...
```
<!-- /dorm:sig -->

Dedicated PostgreSQL `LISTEN` session returned by `async with pool.listen(...) as listener:`.

### `Notification` {#Notification}

<!-- dorm:sig pgdorm.typing:Notification -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class Notification[T = str]:
    pid: int
    channel: str
    payload: T
    reconnected: bool = False
```
<!-- /dorm:sig -->

Payload delivered by PostgreSQL `NOTIFY` and yielded by `Listener`.

---

## Explain, Trace, Telemetry & Doctor

### `ExplainPlan` {#ExplainPlan}

<!-- dorm:sig pgdorm.typing:ExplainPlan -->
```python title="signature"
class ExplainPlan:
    @property
    def node_types(self) -> list[str]: ...
    @property
    def index_names(self) -> list[str]: ...
    @property
    def total_cost(self) -> float: ...
    def summary(self) -> str: ...
    def assert_no_seq_scan(self, *, except_tables: Iterable[type[Table]] = ()) -> None: ...
    def assert_uses_index(self, index_name: str) -> None: ...
    def format_structure(self) -> str: ...
```
<!-- /dorm:sig -->

Parsed PostgreSQL `EXPLAIN (FORMAT JSON)` plan returned by `Pool.explain(...)`. See [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

### `PlanNode` {#PlanNode}

<!-- dorm:sig pgdorm.typing:PlanNode -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PlanNode:
    node_type: str
    operation: str | None = None
    join_type: str | None = None
    relation_name: str | None = None
    index_name: str | None = None
    scan_direction: str | None = None
    parent_relationship: str | None = None
    total_cost: float = 0.0
    sort_key: tuple[str, ...] = ()
    index_cond: str | None = None
    recheck_cond: str | None = None
    hash_cond: str | None = None
    merge_cond: str | None = None
    join_filter: str | None = None
    filter: str | None = None
    plans: tuple[PlanNode, ...] = ()
```
<!-- /dorm:sig -->

Typed node in an `ExplainPlan` tree.

### `Trace` {#Trace}

<!-- dorm:sig pgdorm.typing:Trace -->
```python title="signature"
class Trace:
    @property
    def events(self) -> list[WireFlushInfo]: ...
    @property
    def rtts(self) -> int: ...
    @property
    def statements(self) -> list[ExecutedStmtInfo]: ...
    @property
    def statement_count(self) -> int: ...
    @property
    def all_prepared_cache_hits(self) -> bool: ...
    def n_plus_1_patterns(self, *, threshold: int = 3) -> list[NPlusOnePattern]: ...
    def assert_no_n_plus_1(self, *, threshold: int = 3) -> None: ...
    def format_report(self) -> str: ...
```
<!-- /dorm:sig -->

Wire-level execution trace captured by `async with pool.trace() as tr:`. Records exact round-trip count (`tr.rtts`), wire flushes, and executed statements for deterministic 1-RTT assertions.

### `NPlusOnePattern` {#NPlusOnePattern}

<!-- dorm:sig pgdorm.typing:NPlusOnePattern -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class NPlusOnePattern:
    count: int
    shape_hash: int
    op_tag: str | None
    sql: str
```
<!-- /dorm:sig -->

Structured N+1 pattern entry returned by `Trace.n_plus_1_patterns()`.

### `WireFlushInfo` {#WireFlushInfo}

<!-- dorm:sig pgdorm.typing:WireFlushInfo -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class WireFlushInfo:
    wave_index: int
    statements: tuple[ExecutedStmtInfo, ...]
    sync_count: int
    bytes_sent: int
    bytes_recv: int
    wall_us: int
    pool_wait_us: int = 0
    error_sqlstate: str | None = None
    error_message: str | None = None
```
<!-- /dorm:sig -->

Metadata for a single PostgreSQL wire `Sync` flush recorded inside `Trace.flushes`.

### `ExecutedStmtInfo` {#ExecutedStmtInfo}

<!-- dorm:sig pgdorm.typing:ExecutedStmtInfo -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ExecutedStmtInfo:
    sql: str
    shape_hash: int
    prepared_hit: bool
    rows: int
    rows_affected: int
    op_tag: str | None = None
```
<!-- /dorm:sig -->

Per-statement execution metadata recorded inside `Trace.statements`.

### `TelemetryHook` {#TelemetryHook}

<!-- dorm:sig pgdorm.typing:TelemetryHook -->
```python title="signature"
class TelemetryHook(Protocol):
    def on_flush(self, event: WireFlushInfo) -> None: ...
```
<!-- /dorm:sig -->

Zero-dependency observability protocol passed to `Pool.connect(..., telemetry=...)`, `Pool.set_telemetry(...)`, or `pgdorm.runtime.set_telemetry(...)` (module-level default hook). See [Web API & Telemetry](../story/18_web_api_and_telemetry.md).

### `doctor` {#doctor}

<!-- dorm:sig pgdorm:doctor -->
```python title="signature"
async def doctor(pool: ReadPool | DualPool, *, write_probe: bool = False) -> DoctorReport: ...
```

Used in: [Ch. 18 — The Booking Desk API](../story/18_web_api_and_telemetry.md) · [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Runs non-destructive PostgreSQL readiness checks against `pool` (server version, TLS, SCRAM channel binding, pooler compatibility, `search_path`, and an optional `write_probe=True` round-trip). Returns a `DoctorReport`.

### `DoctorReport` {#DoctorReport}

<!-- dorm:sig pgdorm.typing:DoctorReport -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorReport:
    server_version: str
    server_version_num: int
    pool_mode: PoolMode
    tls_active: bool
    channel_binding: bool
    checks: tuple[DoctorCheck, ...]
    recommended_connect_snippet: str
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Structured diagnostic report returned by `doctor(...)`.

### `DoctorCheck` {#DoctorCheck}

<!-- dorm:sig pgdorm.typing:DoctorCheck -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorCheck:
    name: str
    status: CheckStatus
    detail: str
    remediation: str | None = None
```

Used in: [Cookbook · Operational Doctor & Types](../cookbook/operational_doctor_and_types.md)
<!-- /dorm:sig -->

Individual check result inside `DoctorReport.checks`.

### `CheckStatus` {#CheckStatus}

<!-- dorm:sig pgdorm.typing:CheckStatus -->
```python title="signature"
class CheckStatus(StrEnum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"
```
<!-- /dorm:sig -->

Outcome status of a `DoctorCheck`.


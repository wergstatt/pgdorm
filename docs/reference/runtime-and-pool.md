# Runtime & Pool

The `pgdorm` runtime executes compiled queries over a pure-Python `asyncio` PostgreSQL v3 binary wire pool with 1-RTT pipelining, prepared statement caching, server-side decorrelated CTE JSON aggregation (`JsonMode.SERVER` default), and structured diagnostics.

See [Transactions, Locks & Queues](../story/08_transactions_locks_queue.md), [Pipelining, Prepared & Streaming](../story/10_pipelining_prepared_stream.md), and [Web API & Telemetry](../story/18_web_api_and_telemetry.md).

---

## Pools & Connections

### `PoolConfig` {#PoolConfig}

<!-- dorm:sig pgdorm:PoolConfig -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class PoolConfig:
    acquire_timeout: DurationArg | None = 30.0
    max_lifetime: DurationArg | None = None
    idle_timeout: DurationArg | None = None
    max_queries: int | None = None
    max_waiting: int | None = None
    prepare_threshold: int = 1
    prepared_statements: bool | None = None
    stmt_cache_capacity: int = 256
    test_before_acquire: bool = False
    application_name: str | None = None
    after_connect: AfterConnectHook | None = None
    password: PasswordProvider | None = None
    oauth_token: TokenProvider | None = None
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
class Pool(_PoolDdlMixin, _WriteShortcutsMixin, ReadPool):
    def read_only(self) -> ReadPool: ...
    def as_role(
        self,
        role: Role,
        *,
        local_settings: Mapping[object, object] | None = None,
    ) -> ScopedPool: ...
    async def all[T](self, stmt: Executable[T]) -> list[T]: ...
    async def one[T](self, stmt: Executable[T], *, error: MissingErrorArg = None) -> T: ...
    async def one_or_none[T](self, stmt: Executable[T]) -> T | None: ...
    @overload
    async def scalar[V](self, stmt: Expr[V]) -> V: ...
    @overload
    async def scalar[T](self, stmt: Executable[tuple[T]]) -> T: ...
    @overload
    async def scalar(self, stmt: Executable[object]) -> object: ...
    @overload
    async def scalar_or_none[V](self, stmt: Expr[V]) -> V | None: ...
    @overload
    async def scalar_or_none[T](self, stmt: Executable[tuple[T]]) -> T | None: ...
    @overload
    async def scalar_or_none(self, stmt: Executable[object]) -> object: ...
    @overload
    async def scalars[V](self, stmt: Expr[V]) -> list[V]: ...
    @overload
    async def scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]: ...
    @overload
    async def scalars(self, stmt: Executable[object]) -> list[object]: ...
    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes: ...
    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
    def stream[T](self, stmt: Executable[T], *, batch_size: int = 1000) -> RowStream[T]: ...
    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
    async def copy_in(
        self,
        table: type[Table],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[str] | None = None,
    ) -> int: ...
    async def notify(self, channel: str | Channel[object], payload: object = "") -> None: ...
    def pipeline(self) -> Pipeline: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> _TxContext[ReadTransaction]: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[False] | None = None,
        role: Role | None = None,
    ) -> _TxContext[Transaction]: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> R: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[False] | None = None,
        role: Role | None = None,
    ) -> R: ...
    async def create_all(self, *targets: object) -> list[str]: ...
    async def drop_all(self, *targets: object, cascade: bool = False) -> list[str]: ...
    async def create_schema(self, name: str, *, if_not_exists: bool = True) -> str: ...
    async def drop_schema(self, name: str, *, if_exists: bool = True, cascade: bool = False) -> str: ...
    async def create_database(self, name: str, *, template: str | None = None) -> str: ...
    async def drop_database(self, name: str, *, if_exists: bool = True, force: bool = False) -> str: ...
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
        if_not_exists: bool = True,
    ) -> list[str]: ...
    async def detach_partition(
        self,
        parent: type[Table],
        name: str,
        *,
        concurrently: bool = False,
        finalize: bool = False,
    ) -> str: ...
    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds,
    ) -> str: ...
    async def simulate_scale(
        self,
        table: type[Table],
        *,
        relpages: int,
        reltuples: float,
    ) -> None: ...
    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...
    @overload
    async def insert[T: Table, Out](
        self, row: T | Create[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    async def insert_many[T: Table](self, rows: Sequence[T | Create[T]]) -> list[T]: ...
    @overload
    async def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, Out](
        self,
        target: T,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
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
    async def update[T: Table, Out](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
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
    async def update[T: Table, V, Out](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
    @overload
    async def update_versioned[T: Table](
        self, instance: T, patch: Patch[T], *, into: None = None, tag: str | None = None
    ) -> T: ...
    @overload
    async def update_versioned[T: Table, Out](
        self, instance: T, patch: Patch[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    @overload
    async def delete(self, target: Table, *, into: None = None, tag: str | None = None) -> bool: ...
    @overload
    async def delete[Out](
        self, target: Table, *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    @overload
    async def delete(
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...
    @overload
    async def delete[Out](
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
    @overload
    async def delete[V](
        self,
        target: BoundCol[Table, V],
        pk_value: V,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...
    @overload
    async def delete[V, Out](
        self,
        target: BoundCol[Table, V],
        pk_value: V,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
    async def delete_versioned[T: Table](self, instance: T, *, tag: str | None = None) -> None: ...
```

Used in: [Ch. 1 — First Check-In](../story/01_hello_dorm.md) · [Ch. 2 — Partial Updates & Guardrails](../story/02_patch_and_returning.md) · [Ch. 3 — The 01:00 Herd](../story/03_bulk_insert_and_upsert.md) · [Ch. 4 — A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md) · +46 more
<!-- /dorm:sig -->

Async PostgreSQL connection pool built on Python `asyncio` and `ssl`. Supports `async with await Pool.connect(...) as pool:`.

- **`pool_mode=pgd.enums.PoolMode.TRANSACTION`**: Enables PgBouncer transaction-pooling hygiene (omits startup `options`, injects `set_config('search_path', ..., true)` inside transactions, rejects `temp=pgd.enums.OnCommit.DELETE_ROWS`).
- **`one` / `one_or_none`**: Raise `NoResultError` (for `one`) or `MultipleResultsError` (for both).
- **`retry_transaction`**: Retries `RetryablePgError` (`40001`, `40P01`) with exponential backoff up to `max_attempts`.
- **Unified caller-relative `stmt_index`**: When any multi-statement batch fails on `Pool`, `Transaction`, or a `Pipeline` (including under `--pgdorm-sql-cov` shadow probing), `PostgresError.stmt_index` reports the 0-based index of the caller's failing statement — invisible `BEGIN`, `set_config`, `SAVEPOINT`, and coverage-probe frames never shift the index, and single-statement calls always report `stmt_index=None`.

### `ReadPool` {#ReadPool}

<!-- dorm:sig pgdorm.typing:ReadPool -->
```python title="signature"
class ReadPool:
    @classmethod
    async def connect(
        cls,
        dsn: str,
        *,
        max_size: int = 10,
        search_path: str | Sequence[str] | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
        prepared_statements: bool = True,
        telemetry: TelemetryHook | None = None,
        config: PoolConfig | None = None,
    ) -> Self: ...
    @property
    def dsn(self) -> str: ...
    @property
    def search_path(self) -> str | None: ...
    @property
    def pool_mode(self) -> PoolMode: ...
    @property
    def prepared_statements(self) -> bool: ...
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
    async def close(self) -> None: ...
    def drain(self) -> None: ...
    def stats(self) -> PoolStats: ...
    def set_telemetry(self, hook: TelemetryHook | None) -> None: ...
    def trace(self) -> Trace: ...
    def compile(self, stmt: object) -> CompiledQuery: ...
    def as_role(
        self,
        role: Role,
        *,
        local_settings: Mapping[object, object] | None = None,
    ) -> ScopedReadPool: ...
    async def all[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> list[T]: ...
    async def one[T](
        self, stmt: ReadQuery[T] | BoundQuery[T], *, error: MissingErrorArg = None
    ) -> T: ...
    async def one_or_none[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> T | None: ...
    @overload
    async def scalar[V](self, stmt: Expr[V]) -> V: ...
    @overload
    async def scalar[T](self, stmt: ReadQuery[tuple[T]]) -> T: ...
    @overload
    async def scalar(self, stmt: ReadQuery[object]) -> object: ...
    @overload
    async def scalar_or_none[V](self, stmt: Expr[V]) -> V | None: ...
    @overload
    async def scalar_or_none[T](self, stmt: ReadQuery[tuple[T]]) -> T | None: ...
    @overload
    async def scalar_or_none(self, stmt: ReadQuery[object]) -> object: ...
    @overload
    async def scalars[V](self, stmt: Expr[V]) -> list[V]: ...
    @overload
    async def scalars[T](self, stmt: ReadQuery[tuple[T]]) -> list[T]: ...
    @overload
    async def scalars(self, stmt: ReadQuery[object]) -> list[object]: ...
    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
    @overload
    async def get[T: Table](self, target: type[T], pk_value: PgKeyValue) -> T | None: ...
    @overload
    async def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> T | None: ...
    @overload
    async def exists(self, target: Select[object]) -> bool: ...
    @overload
    async def exists(self, target: type[Table], pk_value: PgKeyValue) -> bool: ...
    @overload
    async def exists[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> bool: ...
    @overload
    async def exists[V](self, target: Col[V], pk_value: V) -> bool: ...
    def stream[T](self, stmt: ReadQuery[T], *, batch_size: int = 1000) -> RowStream[T]: ...
    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan: ...
    def pipeline(self) -> ReadPipeline: ...
    def read_transaction(
        self,
        options: TxOptions | None = None,
        *,
        role: Role | None = None,
    ) -> _TxContext[ReadTransaction]: ...
    @overload
    def listen[P](
        self,
        channel: Channel[P],
        *extra_channels: str,
        into: None = None,
        auto_reconnect: bool = False,
    ) -> _ListenContext[P]: ...
    @overload
    def listen[P](
        self,
        channel: str,
        *extra_channels: str,
        into: type[P],
        auto_reconnect: bool = False,
    ) -> _ListenContext[P]: ...
    @overload
    def listen(
        self,
        channel: str,
        *extra_channels: str,
        into: None = None,
        auto_reconnect: bool = False,
    ) -> _ListenContext[str]: ...
```
<!-- /dorm:sig -->

Read-only view returned by `Pool.read_only()`. Statically restricts execution to `ReadQuery[RetT]` statements (type checkers reject `Insert`, `Update`, `Delete`, and `Merge`).

### `ScopedPool` {#ScopedPool}

<!-- dorm:sig pgdorm:ScopedPool -->
```python title="signature"
class ScopedPool(_WriteShortcutsMixin, ScopedReadPool):
    def read_only(self) -> ScopedReadPool: ...
    async def all[T](self, stmt: Executable[T]) -> list[T]: ...
    async def one[T](self, stmt: Executable[T], *, error: MissingErrorArg = None) -> T: ...
    async def one_or_none[T](self, stmt: Executable[T]) -> T | None: ...
    @overload
    async def scalar[V](self, stmt: Expr[V]) -> V: ...
    @overload
    async def scalar[T](self, stmt: Executable[tuple[T]]) -> T: ...
    @overload
    async def scalar(self, stmt: Executable[object]) -> object: ...
    @overload
    async def scalar_or_none[V](self, stmt: Expr[V]) -> V | None: ...
    @overload
    async def scalar_or_none[T](self, stmt: Executable[tuple[T]]) -> T | None: ...
    @overload
    async def scalar_or_none(self, stmt: Executable[object]) -> object: ...
    @overload
    async def scalars[V](self, stmt: Expr[V]) -> list[V]: ...
    @overload
    async def scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]: ...
    @overload
    async def scalars(self, stmt: Executable[object]) -> list[object]: ...
    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes: ...
    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
    def stream[T](self, stmt: Executable[T], *, batch_size: int = 1000) -> RowStream[T]: ...
    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
    async def copy_in(
        self,
        table: type[Table],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[str] | None = None,
    ) -> int: ...
    async def notify(self, channel: str | Channel[object], payload: object = "") -> None: ...
    def pipeline(self) -> Pipeline: ...
    @overload
    def transaction(
        self, options: TxOptions | None = None, *, read_only: Literal[True]
    ) -> _TxContext[ReadTransaction]: ...
    @overload
    def transaction(
        self, options: TxOptions | None = None, *, read_only: Literal[False] | None = None
    ) -> _TxContext[Transaction]: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[True],
    ) -> R: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[False] | None = None,
    ) -> R: ...
    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...
    @overload
    async def insert[T: Table, Out](
        self, row: T | Create[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    async def insert_many[T: Table](self, rows: Sequence[T | Create[T]]) -> list[T]: ...
    @overload
    async def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, Out](
        self,
        target: T,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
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
    async def update[T: Table, Out](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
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
    async def update[T: Table, V, Out](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
    @overload
    async def update_versioned[T: Table](
        self, instance: T, patch: Patch[T], *, into: None = None, tag: str | None = None
    ) -> T: ...
    @overload
    async def update_versioned[T: Table, Out](
        self, instance: T, patch: Patch[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    @overload
    async def delete(self, target: Table, *, into: None = None, tag: str | None = None) -> bool: ...
    @overload
    async def delete[Out](
        self, target: Table, *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    @overload
    async def delete(
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...
    @overload
    async def delete[Out](
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
    @overload
    async def delete[V](
        self,
        target: BoundCol[Table, V],
        pk_value: V,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...
    @overload
    async def delete[V, Out](
        self,
        target: BoundCol[Table, V],
        pk_value: V,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
    async def delete_versioned[T: Table](self, instance: T, *, tag: str | None = None) -> None: ...
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Zero-cost, PgBouncer-safe read-write pool view returned by `Pool.as_role(role, local_settings=...)`. Fuses `BEGIN`, `set_config('role', ..., true)`, transaction-local settings, query, and `COMMIT` into 1 RTT. See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `ScopedReadPool` {#ScopedReadPool}

<!-- dorm:sig pgdorm:ScopedReadPool -->
```python title="signature"
class ScopedReadPool:
    @property
    def role(self) -> Role: ...
    @property
    def local_settings(self) -> frozendict[str, str]: ...
    @property
    def pool_mode(self) -> PoolMode: ...
    @property
    def search_path(self) -> str | None: ...
    def compile(self, stmt: object) -> CompiledQuery: ...
    def trace(self) -> Trace: ...
    async def all[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> list[T]: ...
    async def one[T](
        self, stmt: ReadQuery[T] | BoundQuery[T], *, error: MissingErrorArg = None
    ) -> T: ...
    async def one_or_none[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> T | None: ...
    @overload
    async def scalar[V](self, stmt: Expr[V]) -> V: ...
    @overload
    async def scalar[T](self, stmt: ReadQuery[tuple[T]]) -> T: ...
    @overload
    async def scalar(self, stmt: ReadQuery[object]) -> object: ...
    @overload
    async def scalar_or_none[V](self, stmt: Expr[V]) -> V | None: ...
    @overload
    async def scalar_or_none[T](self, stmt: ReadQuery[tuple[T]]) -> T | None: ...
    @overload
    async def scalar_or_none(self, stmt: ReadQuery[object]) -> object: ...
    @overload
    async def scalars[V](self, stmt: Expr[V]) -> list[V]: ...
    @overload
    async def scalars[T](self, stmt: ReadQuery[tuple[T]]) -> list[T]: ...
    @overload
    async def scalars(self, stmt: ReadQuery[object]) -> list[object]: ...
    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
    @overload
    async def get[T: Table](self, target: type[T], pk_value: PgKeyValue) -> T | None: ...
    @overload
    async def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> T | None: ...
    @overload
    async def exists(self, target: Select[object]) -> bool: ...
    @overload
    async def exists(self, target: type[Table], pk_value: PgKeyValue) -> bool: ...
    @overload
    async def exists[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> bool: ...
    @overload
    async def exists[V](self, target: Col[V], pk_value: V) -> bool: ...
    def stream[T](self, stmt: ReadQuery[T], *, batch_size: int = 1000) -> RowStream[T]: ...
    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan: ...
    def pipeline(self) -> ReadPipeline: ...
    def read_transaction(
        self,
        options: TxOptions | None = None,
    ) -> _TxContext[ReadTransaction]: ...
```

Used in: [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Zero-cost, PgBouncer-safe read-only pool view returned by `ReadPool.as_role(...)` or `ScopedPool.read_only()`. Statically enforces read-only queries under a declarative `pgd.Role` in 1 RTT. See [Declarative RBAC & Row-Level Security](../guide/rbac-and-rls.md).

### `PoolMode` {#PoolMode}

<!-- dorm:sig pgdorm.typing:PoolMode -->
```python title="signature"
class PoolMode(StrEnum):
    DIRECT = "direct"
    SESSION = "session"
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
    connections_open: int
    connections_idle: int
    connections_in_use: int
    connections_opened: int
    connections_closed: int
    queries_executed: int
    rtts_total: int
    prepared_hits: int
    prepared_misses: int
    errors_total: int
    wall_us_total: int
    bytes_sent_total: int = 0
    bytes_recv_total: int = 0
```
<!-- /dorm:sig -->

Point-in-time snapshot of pool capacity, active/idle connections, waiter queue depth, and prepared statement cache size returned by `Pool.stats()`.

### `Connection` {#Connection}

<!-- dorm:sig pgdorm.typing:Connection -->
```python title="signature"
class Connection:
    async def all[T](self, stmt: Executable[T]) -> list[T]: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
    async def set_config(self, name: str, value: str) -> None: ...
```
<!-- /dorm:sig -->

Dedicated session wrapper passed to `Pool.connect(..., config=pgd.PoolConfig(after_connect=...))` for per-connection initialization.

### `DualPool` {#DualPool}

<!-- dorm:sig pgdorm:DualPool -->
```python title="signature"
class DualPool(_DualDdlMixin, _WriteShortcutsMixin):
    @classmethod
    async def connect(
        cls,
        tx_dsn: str,
        direct_dsn: str,
        *,
        tx_max_size: int = 10,
        direct_max_size: int = 4,
        search_path: str | Sequence[str] | None = None,
        prepared_statements: bool = True,
        tx_config: PoolConfig | None = None,
        direct_config: PoolConfig | None = None,
    ) -> Self: ...
    @property
    def tx(self) -> Pool: ...
    @property
    def direct(self) -> Pool: ...
    @property
    def dsn(self) -> str: ...
    @property
    def search_path(self) -> str | None: ...
    @property
    def prepared_statements(self) -> bool: ...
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
    async def close(self) -> None: ...
    def drain(self) -> None: ...
    def stats(self) -> DualPoolStats: ...
    def set_telemetry(self, hook: TelemetryHook | None) -> None: ...
    def trace(self) -> Trace: ...
    def compile(self, stmt: object) -> CompiledQuery: ...
    def read_only(self) -> ReadPool: ...
    def as_role(
        self, role: Role, *, local_settings: Mapping[object, object] | None = None
    ) -> ScopedPool: ...
    async def all[T](self, stmt: Executable[T]) -> list[T]: ...
    async def one[T](self, stmt: Executable[T], *, error: MissingErrorArg = None) -> T: ...
    async def one_or_none[T](self, stmt: Executable[T]) -> T | None: ...
    @overload
    async def scalar[V](self, stmt: Expr[V]) -> V: ...
    @overload
    async def scalar[T](self, stmt: Executable[tuple[T]]) -> T: ...
    @overload
    async def scalar(self, stmt: Executable[object]) -> object: ...
    @overload
    async def scalar_or_none[V](self, stmt: Expr[V]) -> V | None: ...
    @overload
    async def scalar_or_none[T](self, stmt: Executable[tuple[T]]) -> T | None: ...
    @overload
    async def scalar_or_none(self, stmt: Executable[object]) -> object: ...
    @overload
    async def scalars[V](self, stmt: Expr[V]) -> list[V]: ...
    @overload
    async def scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]: ...
    @overload
    async def scalars(self, stmt: Executable[object]) -> list[object]: ...
    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes: ...
    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
    @overload
    async def get[T: Table](self, target: type[T], pk_value: PgKeyValue) -> T | None: ...
    @overload
    async def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> T | None: ...
    @overload
    async def exists(self, target: Select[object]) -> bool: ...
    @overload
    async def exists(self, target: type[Table], pk_value: PgKeyValue) -> bool: ...
    @overload
    async def exists[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> bool: ...
    @overload
    async def exists[V](self, target: Col[V], pk_value: V) -> bool: ...
    def stream[T](self, stmt: Executable[T], *, batch_size: int = 1000) -> RowStream[T]: ...
    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
    async def copy_in(
        self,
        table: type[Table],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[str] | None = None,
    ) -> int: ...
    async def notify(self, channel: str | Channel[object], payload: object = "") -> None: ...
    @overload
    def listen[P](
        self,
        channel: Channel[P],
        *extra_channels: str,
        into: None = None,
        auto_reconnect: bool = False,
    ) -> _ListenContext[P]: ...
    @overload
    def listen[P](
        self,
        channel: str,
        *extra_channels: str,
        into: type[P],
        auto_reconnect: bool = False,
    ) -> _ListenContext[P]: ...
    @overload
    def listen(
        self,
        channel: str,
        *extra_channels: str,
        into: None = None,
        auto_reconnect: bool = False,
    ) -> _ListenContext[str]: ...
    def pipeline(self) -> Pipeline: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> _TxContext[ReadTransaction]: ...
    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[False] | None = None,
        role: Role | None = None,
    ) -> _TxContext[Transaction]: ...
    def read_transaction(
        self, options: TxOptions | None = None, *, role: Role | None = None
    ) -> _TxContext[ReadTransaction]: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> R: ...
    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[False] | None = None,
        role: Role | None = None,
    ) -> R: ...
    async def create_all(self, *targets: object) -> list[str]: ...
    async def drop_all(self, *targets: object, cascade: bool = False) -> list[str]: ...
    async def create_schema(self, name: str, *, if_not_exists: bool = True) -> str: ...
    async def drop_schema(self, name: str, *, if_exists: bool = True, cascade: bool = False) -> str: ...
    async def create_database(self, name: str, *, template: str | None = None) -> str: ...
    async def drop_database(self, name: str, *, if_exists: bool = True, force: bool = False) -> str: ...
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
        if_not_exists: bool = True,
    ) -> list[str]: ...
    async def detach_partition(
        self,
        parent: type[Table],
        name: str,
        *,
        concurrently: bool = False,
        finalize: bool = False,
    ) -> str: ...
    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds,
    ) -> str: ...
    async def simulate_scale(
        self,
        table: type[Table],
        *,
        relpages: int,
        reltuples: float,
    ) -> None: ...
    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...
    @overload
    async def insert[T: Table, Out](
        self, row: T | Create[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    async def insert_many[T: Table](self, rows: Sequence[T | Create[T]]) -> list[T]: ...
    @overload
    async def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, Out](
        self,
        target: T,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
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
    async def update[T: Table, Out](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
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
    async def update[T: Table, V, Out](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
    @overload
    async def update_versioned[T: Table](
        self, instance: T, patch: Patch[T], *, into: None = None, tag: str | None = None
    ) -> T: ...
    @overload
    async def update_versioned[T: Table, Out](
        self, instance: T, patch: Patch[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    @overload
    async def delete(self, target: Table, *, into: None = None, tag: str | None = None) -> bool: ...
    @overload
    async def delete[Out](
        self, target: Table, *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    @overload
    async def delete(
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...
    @overload
    async def delete[Out](
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
    @overload
    async def delete[V](
        self,
        target: BoundCol[Table, V],
        pk_value: V,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...
    @overload
    async def delete[V, Out](
        self,
        target: BoundCol[Table, V],
        pk_value: V,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
    async def delete_versioned[T: Table](self, instance: T, *, tag: str | None = None) -> None: ...
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Paired connection pool manager for PgBouncer and transaction-pooler deployments: opens `tx` (`PoolMode.TRANSACTION`) for everyday request queries and `direct` (`PoolMode.DIRECT`) for `LISTEN`/`NOTIFY`, advisory locks, `pgd.doctor(...)`, and migrations. See [Production Apps & Wiring](../guide/production-apps.md#pgbouncer-deployments-pgddualpool).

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
    base_delay: DurationArg = 0.05
    max_delay: DurationArg = 1.0
```

Used in: [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md)
<!-- /dorm:sig -->

Immutable retry and exponential-backoff configuration (`max_attempts`, `base_delay`, `max_delay`) passed to `Pool.retry_transaction(..., retry=pgd.RetryPolicy(...))` for transient PostgreSQL `40001` / `40P01` failures. See [House Rules & Error Fixes](../guide/house-rules-and-errors.md).

### `TxOptions` {#TxOptions}

<!-- dorm:sig pgdorm:TxOptions -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class TxOptions:
    isolation: IsolationLevel | None = None
    read_only: bool | None = None
    deferrable: bool = False
    local_settings: LocalSettings | None = None
    role: object | None = None
    max_savepoints: int = 64
    statement_timeout: timedelta | None = None
    lock_timeout: timedelta | None = None
    idle_in_transaction_session_timeout: timedelta | None = None
```

Used in: [Ch. 8 — The 3 AM Task Board](../story/08_transactions_locks_queue.md) · [Ch. 14 — Lisbon Can't See Porto](../story/14_multitenancy_rls.md) · [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md) · [RBAC & Row-Level Security](../guide/rbac-and-rls.md)
<!-- /dorm:sig -->

Immutable transaction configuration (`isolation`, `read_only`, `deferrable`, `local_settings`, `max_savepoints`, `role`) passed to `Pool.transaction(...)`, `Pool.read_transaction(...)`, and `Pool.retry_transaction(...)`. See [Multitenancy & RLS](../story/14_multitenancy_rls.md).

### `ExplainOptions` {#ExplainOptions}

<!-- dorm:sig pgdorm:ExplainOptions -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ExplainOptions:
    analyze: bool = False
    buffers: bool = False
    settings: bool = False
    wal: bool = False
    timing: bool = True
    generic_plan: bool = False
    disable_seqscan: bool = False
    role: object | None = None
    local_settings: LocalSettings | None = None
```

Used in: [Ch. 4 — A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md) · [Ch. 6 — No Double Bookings](../story/06_temporal_bookings.md) · [Ch. 9 — The Endless Guest List](../story/09_keyset_pagination_plans.md) · [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · +1 more
<!-- /dorm:sig -->

Immutable `EXPLAIN` configuration (`disable_seqscan=True`, `analyze=False`, `buffers=False`, `generic_plan=False`, `local_settings=None`, `role=None`) passed to `Pool.explain(...)` and `ReadTransaction.explain(...)`. See [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

### `StageOptions` {#StageOptions}

<!-- dorm:sig pgdorm:StageOptions -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class StageOptions:
    index_on: tuple[object, ...] = ()
    analyze: bool = True
    by_name: bool = False
    exclude: Sequence[object] | None = None
```

Used in: [Ch. 13 — The Nightly Feed](../story/13_staging_and_merge_import.md) · [Cookbook · Bulk Reconciliation & Staging](../cookbook/bulk_reconciliation_staging.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md)
<!-- /dorm:sig -->

Immutable ephemeral staging configuration (`index_on=()`, `analyze=True`, `by_name=False`, `exclude=()`) passed to `Pipeline.stage(...)` for 1-RTT `pg_temp` bulk staging. See [Staging & MERGE Import](../story/13_staging_and_merge_import.md).

---

## Transactions & Pipelining

### `Transaction` {#Transaction}

<!-- dorm:sig pgdorm:Transaction -->
```python title="signature"
class Transaction(ReadTransaction):
    async def all[T](self, stmt: Executable[T]) -> list[T]: ...
    async def one[T](self, stmt: Executable[T], *, error: MissingErrorArg = None) -> T: ...
    async def one_or_none[T](self, stmt: Executable[T]) -> T | None: ...
    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes: ...
    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan: ...
    def stream[T](self, stmt: Executable[T], *, batch_size: int = 1000) -> AsyncIterator[list[T]]: ...
    def on_commit(self, callback: OnCommitCb) -> None: ...
    async def execute(self, stmt: Executable[object]) -> int: ...
    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...
    @overload
    async def insert[T: Table, Out](
        self, row: T | Create[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    async def insert_many[T: Table](self, rows: Sequence[T | Create[T]]) -> list[T]: ...
    @overload
    async def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: BoundCol[T, object] | None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...
    @overload
    async def update[T: Table, Out](
        self,
        target: T | PgKeyValue,
        patch: Patch[T],
        *,
        by: BoundCol[T, object] | None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...
    @overload
    async def update_versioned[T: Table](
        self, instance: T, patch: Patch[T], *, into: None = None, tag: str | None = None
    ) -> T: ...
    @overload
    async def update_versioned[T: Table, Out](
        self, instance: T, patch: Patch[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    @overload
    async def delete(self, target: Table, *, into: None = None, tag: str | None = None) -> bool: ...
    @overload
    async def delete[Out](
        self, target: Table, *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    @overload
    async def delete(
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...
    @overload
    async def delete[Out](
        self, target: type[Table], pk_value: PgKeyValue, *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    @overload
    async def delete[V](
        self, target: BoundCol[Table, V], pk_value: V, *, into: None = None, tag: str | None = None
    ) -> bool: ...
    @overload
    async def delete[V, Out](
        self, target: BoundCol[Table, V], pk_value: V, *, into: type[Out], tag: str | None = None
    ) -> Out: ...
    async def delete_versioned[T: Table](self, instance: T, *, tag: str | None = None) -> None: ...
    async def copy_in(
        self,
        table: type[Table],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[str] | None = None,
    ) -> int: ...
    async def stage(
        self,
        table: type[Table],
        rows: Sequence[object],
        options: StageOptions | None = None,
    ) -> None: ...
    async def lock(
        self,
        *tables: type[Table],
        mode: TableLockMode = TableLockMode.SHARE_UPDATE_EXCLUSIVE,
        timeout: float | timedelta | None = None,
        nowait: bool = False,
        reason: str | None = None,
    ) -> None: ...
    async def notify(self, channel: str | Channel[object], payload: object = "") -> None: ...
    async def advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> None: ...
    async def try_advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> bool: ...
    async def create_partitions(
        self,
        parent: type[Table],
        specs: Sequence[tuple[str, PartitionBounds]],
        *,
        if_not_exists: bool = True,
    ) -> list[str]: ...
    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds,
    ) -> str: ...
    async def iterate_keyed[T: Table](
        self,
        state_table: type[T],
        *,
        seed: object = None,
        step: Callable[[type[T]], object] | object,
        max_rounds: int = 64,
    ) -> KeyedFixpointResult[T]: ...
    def pipeline(self, *, commit: bool = False) -> Pipeline: ...
```

Used in: [Ch. 8 — The 3 AM Task Board](../story/08_transactions_locks_queue.md) · [Renovations Ch. 3 — Signed Work Orders](../migrations/03_versioned_migrations.md) · [Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md) · [Cookbook · Graph Topology & Shortest Paths](../cookbook/graph-topology-and-paths.md) · +1 more
<!-- /dorm:sig -->

Active read-write transaction context returned by `async with pool.transaction() as tx:`. Fuses lazy `BEGIN`, `local_settings` (`set_config(..., true)`), and `COMMIT` into minimal round-trips. Enforces `max_savepoints` (`SubtransactionLimitError`).

- **`tx.iterate_keyed(state_table, *, seed=..., step=..., max_rounds=64)`**: Executes pure-SQL keyed fixpoint recursion (`USING KEY` semantics) inside a keyed `pg_temp` table (`temp=pgd.enums.OnCommit.DROP` with at least one `pgd.pk()` column). Runs fused 1-RTT pipeline rounds until every DML statement targeting `state_table` reports `rows_affected == 0`, returning a `KeyedFixpointResult`. Under `PoolMode.TRANSACTION` (PgBouncer), `state_table` must use `temp=pgd.enums.OnCommit.DROP` (rejects `OnCommit.DELETE_ROWS` with `QueryBuildError`). Re-running with a non-`None` `seed` in the same transaction resets `state_table` automatically; pass `seed=None` to continue from pre-staged rows. Raises `QueryBuildError` if convergence is not reached within `max_rounds`. See [Extensions & Typed JSONB](../guide/extensions-and-jsonb.md).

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
class ReadTransaction:
    @property
    def search_path(self) -> str | None: ...
    @property
    def pool_mode(self) -> PoolMode: ...
    def compile(self, stmt: object) -> CompiledQuery: ...
    async def all[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> list[T]: ...
    async def one[T](
        self, stmt: ReadQuery[T] | BoundQuery[T], *, error: MissingErrorArg = None
    ) -> T: ...
    async def one_or_none[T](self, stmt: ReadQuery[T] | BoundQuery[T]) -> T | None: ...
    @overload
    async def scalar[V](self, stmt: Expr[V]) -> V: ...
    @overload
    async def scalar[T](self, stmt: ReadQuery[tuple[T]]) -> T: ...
    @overload
    async def scalar(self, stmt: object) -> object: ...
    @overload
    async def scalar_or_none[V](self, stmt: Expr[V]) -> V | None: ...
    @overload
    async def scalar_or_none[T](self, stmt: ReadQuery[tuple[T]]) -> T | None: ...
    @overload
    async def scalar_or_none(self, stmt: object) -> object: ...
    @overload
    async def scalars[V](self, stmt: Expr[V]) -> list[V]: ...
    @overload
    async def scalars[T](self, stmt: ReadQuery[tuple[T]]) -> list[T]: ...
    @overload
    async def scalars(self, stmt: object) -> list[object]: ...
    @overload
    async def get[T: Table](self, target: type[T], pk_value: PgKeyValue) -> T | None: ...
    @overload
    async def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> T | None: ...
    @overload
    async def exists(self, target: Select[object]) -> bool: ...
    @overload
    async def exists(self, target: type[Table], pk_value: PgKeyValue) -> bool: ...
    @overload
    async def exists[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> bool: ...
    @overload
    async def exists[V](self, target: Col[V], pk_value: V) -> bool: ...
    async def json(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one(self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes: ...
    async def json_one_or_none(
        self, stmt: ReadQuery[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None: ...
    async def explain(
        self,
        stmt: ReadQuery[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan: ...
    def stream[T](self, stmt: ReadQuery[T], *, batch_size: int = 1000) -> AsyncIterator[list[T]]: ...
    def savepoint(self) -> Savepoint: ...
    def pipeline(self, *, commit: bool = False) -> ReadPipeline: ...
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

PostgreSQL transaction isolation level configured on `pgd.TxOptions(isolation=...)` and passed to `Pool.transaction(...)` and `Pool.retry_transaction(...)`.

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
    def add[T](self, stmt: Executable[T]) -> PipeHandle[T]: ...
    @overload
    def insert[T: Table](
        self,
        row: T | Create[T],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...
    @overload
    def insert[T: Table, Out](
        self,
        row: T | Create[T],
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> PipeHandle[Out]: ...
    @overload
    def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...
    @overload
    def update[T: Table](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: BoundCol[T, object] | None = None,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...
    @overload
    def update[T: Table, Out](
        self,
        target: T | PgKeyValue,
        patch: Patch[T],
        *,
        by: BoundCol[T, object] | None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> PipeHandle[Out]: ...
    @overload
    def delete(
        self,
        target: Table,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[object]: ...
    @overload
    def delete[Out](
        self,
        target: Table,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> PipeHandle[Out]: ...
    @overload
    def delete(
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[object]: ...
    @overload
    def delete[Out](
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> PipeHandle[Out]: ...
    @overload
    def delete[V](
        self,
        target: BoundCol[Table, V],
        pk_value: V,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[object]: ...
    @overload
    def delete[V, Out](
        self,
        target: BoundCol[Table, V],
        pk_value: V,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> PipeHandle[Out]: ...
    def stage(
        self,
        table: type[Table],
        rows: Sequence[object],
        options: StageOptions | None = None,
    ) -> None: ...
    def lock(
        self,
        *tables: type[Table],
        mode: TableLockMode = TableLockMode.SHARE_UPDATE_EXCLUSIVE,
        timeout: float | timedelta | None = None,
        nowait: bool = False,
        reason: str | None = None,
    ) -> None: ...
    def notify(self, channel: str | Channel[object], payload: object = "") -> None: ...
    def advisory_xact_lock(
        self,
        key: AdvisoryLockKey,
        *,
        shared: bool = False,
    ) -> None: ...
```
<!-- /dorm:sig -->

Batches multiple statements into a single PostgreSQL v3 `Sync` flush (1 RTT). Statements queued via `pipe.add(...)` resolve when the `async with pool.pipeline() as pipe:` block exits. See [Pipelining, Prepared & Streaming](../story/10_pipelining_prepared_stream.md).

### `PipeHandle` {#PipeHandle}

<!-- dorm:sig pgdorm.typing:PipeHandle -->
```python title="signature"
class PipeHandle[T]:
    @property
    def rows_affected(self) -> int: ...
    def all(self) -> list[T]: ...
    def one(self, *, error: _MissingErr = None) -> T: ...
    def one_or_none(self) -> T | None: ...
    def scalar(self, *, error: _MissingErr = None) -> object: ...
    def scalar_or_none(self) -> object: ...
    def scalars(self) -> list[object]: ...
```
<!-- /dorm:sig -->

Future-like result handle returned by `Pipeline.add(...)`. Read its hydrated rows after the `pipeline()` context manager completes.

---

## Streaming

### `RowStream` {#RowStream}

<!-- dorm:sig pgdorm.typing:RowStream -->
```python title="signature"
class RowStream[RetT]:
    async def aclose(self) -> None: ...
```
<!-- /dorm:sig -->

Async iterator returned by `Pool.stream(...)`, fetching rows in server-side portal batches (`batch_size`) without buffering the entire result set in memory.

## LISTEN / NOTIFY

### `Channel` {#Channel}

<!-- dorm:sig pgdorm:Channel -->
```python title="signature"
class Channel[T = str]:
    @property
    def name(self) -> str: ...
    @property
    def payload_type(self) -> object: ...
    def build_decoder(self) -> Callable[[str], T]: ...
    def encode_payload(self, payload: object) -> str: ...
```

Used in: [Ch. 8 — The 3 AM Task Board](../story/08_transactions_locks_queue.md)
<!-- /dorm:sig -->

Typed PostgreSQL `LISTEN`/`NOTIFY` channel descriptor binding a validated channel name to a payload type (Pydantic `BaseModel`, dataclass, discriminated union, or scalar), enabling typed `pool.notify(channel, payload)` encoding and `pool.listen(channel)` decoding.

### `Listener` {#Listener}

<!-- dorm:sig pgdorm.typing:Listener -->
```python title="signature"
class Listener[T = str]:
    async def listen(self, channel: str | Channel[object]) -> None: ...
    async def unlisten(self, channel: str | Channel[object]) -> None: ...
    async def unlisten_all(self) -> None: ...
    async def recv(
        self,
        *,
        timeout: float | timedelta | None = None,
    ) -> Notification[T] | None: ...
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
    def seq_scan_tables(self) -> tuple[str, ...]: ...
    @property
    def has_seq_scan(self) -> bool: ...
    @property
    def total_cost(self) -> float: ...
    @property
    def plan_rows(self) -> float: ...
    @property
    def actual_rows(self) -> float | None: ...
    @property
    def shared_hit_blocks(self) -> int | None: ...
    @property
    def shared_read_blocks(self) -> int | None: ...
    @property
    def temp_read_blocks(self) -> int | None: ...
    @property
    def temp_written_blocks(self) -> int | None: ...
    def summary(self) -> str: ...
    def format_structure(self) -> str: ...
    def assert_no_seq_scan(self, *, except_tables: Iterable[type[Table]] = ()) -> None: ...
    def assert_uses_index(self, index_name: str) -> None: ...
    def assert_index_only_scan(self, index_name: str) -> None: ...
    def assert_no_temp_spill(self) -> None: ...
    def policy_violations(self, policy: ExplainPolicy) -> tuple[str, ...]: ...
    def assert_policy(self, policy: ExplainPolicy) -> None: ...
```
<!-- /dorm:sig -->

Parsed PostgreSQL `EXPLAIN (FORMAT JSON)` plan returned by `Pool.explain(...)`, `ReadPool.explain(...)`, `Transaction.explain(...)`, and `ScopedPool.explain(...)`. Exposes structural plan assertions (`assert_no_seq_scan`, `assert_uses_index`, `assert_index_only_scan`), a cost- and timing-free `format_structure()` tree for Syrupy snapshots, and optional runtime timing/buffer counters (`planning_time_ms`, `execution_time_ms`, `actual_rows`, `shared_hit_blocks`, `shared_read_blocks`, `temp_read_blocks`, `temp_written_blocks`, `assert_no_temp_spill()`) when run with `ExplainOptions(analyze=True, buffers=True)`. See [Planner Guardrails](../guide/house-rules-and-errors.md#planner-guardrails-poolexplain) and [Keyset Pagination & Plans](../story/09_keyset_pagination_plans.md).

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
    startup_cost: float = 0.0
    total_cost: float = 0.0
    plan_rows: int | None = None
    plan_width: int | None = None
    actual_rows: float | None = None
    actual_loops: int | None = None
    actual_total_time_ms: float | None = None
    rows_removed_by_filter: int | None = None
    heap_fetches: int | None = None
    shared_hit_blocks: int | None = None
    shared_read_blocks: int | None = None
    temp_read_blocks: int | None = None
    temp_written_blocks: int | None = None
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

Typed node in an `ExplainPlan` tree, including optional `ANALYZE` / `BUFFERS` metrics (`startup_cost`, `plan_rows`, `plan_width`, `actual_rows`, `actual_loops`, `actual_total_time_ms`, `rows_removed_by_filter`, `heap_fetches`, `shared_hit_blocks`, `shared_read_blocks`, `temp_read_blocks`, `temp_written_blocks`).

### `ExplainPolicy` {#ExplainPolicy}

<!-- dorm:sig pgdorm:ExplainPolicy -->
```python title="signature"
@dataclass(frozen=True, kw_only=True, slots=True)
class ExplainPolicy:
    max_total_cost: float | None = None
    forbid_seq_scan: bool = True
    forbid_temp_spill: bool = True
    except_tables: tuple[type[Table], ...] = ()
```

Used in: [Cookbook · Zero-Mock Testing & Factories](../cookbook/testing_factories_and_matchers.md) · [Testing Your App](../story/20_testing_your_app.md)
<!-- /dorm:sig -->

Declarative query-plan guardrail policy (`forbid_seq_scan`, `forbid_temp_spill`, `max_total_cost`, `except_tables`) evaluated by `ExplainPlan.policy_violations(...)`, `ExplainPlan.assert_policy(...)`, and `pgdorm.testing.vet_plans(...)`.

### `Trace` {#Trace}

<!-- dorm:sig pgdorm.typing:Trace -->
```python title="signature"
class Trace:
    @property
    def events(self) -> list[WireFlushInfo]: ...
    @property
    def flushes(self) -> list[WireFlushInfo]: ...
    @property
    def rtts(self) -> int: ...
    @property
    def bytes_sent(self) -> int: ...
    @property
    def bytes_recv(self) -> int: ...
    @property
    def wall_us(self) -> int: ...
    @property
    def statements(self) -> list[ExecutedStmtInfo]: ...
    @property
    def statement_count(self) -> int: ...
    @property
    def sqls(self) -> tuple[str, ...]: ...
    @property
    def all_prepared_cache_hits(self) -> bool: ...
    def n_plus_1_patterns(self, *, threshold: int = 3) -> list[NPlusOnePattern]: ...
    def assert_no_n_plus_1(self, *, threshold: int = 3) -> None: ...
    def format_report(self) -> str: ...
    def to_snapshot_dict(self) -> dict[str, object]: ...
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
    wave_index: int = 0
    statements: tuple[ExecutedStmtInfo, ...] = ()
    sync_count: int = 1
    bytes_sent: int = 0
    bytes_recv: int = 0
    wall_us: int = 0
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
    op_tag: str | None = None
    shape_hash: int = 0
    prepared_hit: bool = False
    rows: int = 0
    rows_affected: int = 0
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

